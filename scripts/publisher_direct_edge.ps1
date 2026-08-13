param(
    [Parameter(Mandatory = $true)][string]$Profile,
    [Parameter(Mandatory = $true)][string]$Url,
    [Parameter(Mandatory = $true)][string]$DownloadDirectory,
    [int]$TimeoutSeconds = 60
)

$ErrorActionPreference = "Stop"
$OutputEncoding = [Console]::OutputEncoding = [Text.UTF8Encoding]::new()
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
Add-Type @'
using System;
using System.Runtime.InteropServices;
public static class PublisherEdgeNative {
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern void keybd_event(byte key, byte scan, uint flags, UIntPtr extra);
  public static void Enter(IntPtr h) {
    SetForegroundWindow(h);
    keybd_event(0x0D, 0, 0, UIntPtr.Zero); keybd_event(0x0D, 0, 2, UIntPtr.Zero);
  }
}
'@

$directories = @($DownloadDirectory, (Join-Path $env:USERPROFILE "Downloads"))
$before = @{}
foreach ($directory in $directories) {
    if (Test-Path -LiteralPath $directory) {
        Get-ChildItem -LiteralPath $directory -File -ErrorAction SilentlyContinue |
            ForEach-Object { $before[$_.FullName] = "$($_.LastWriteTimeUtc.Ticks):$($_.Length)" }
    }
}
$saveAsChinese = -join ([char[]](0x53E6, 0x5B58, 0x4E3A))
$edge = @(
    (Join-Path ${env:ProgramFiles(x86)} "Microsoft/Edge/Application/msedge.exe"),
    (Join-Path $env:ProgramFiles "Microsoft/Edge/Application/msedge.exe"),
    (Join-Path $env:LOCALAPPDATA "Microsoft/Edge/Application/msedge.exe")
) | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
if (-not $edge) { Write-Output "ERROR|Microsoft Edge was not found"; exit 1 }

$edgeProcess = Start-Process -FilePath $edge -ArgumentList "--user-data-dir=$Profile","--no-proxy-server",$Url -PassThru
$rootPid = [uint32]$edgeProcess.Id
$deadline = [DateTime]::UtcNow.AddSeconds($TimeoutSeconds)
$saveRequested = $false
while ([DateTime]::UtcNow -lt $deadline) {
    foreach ($directory in $directories) {
        if (-not (Test-Path -LiteralPath $directory)) { continue }
        $newFile = Get-ChildItem -LiteralPath $directory -File -ErrorAction SilentlyContinue |
            Where-Object {
                $_.Extension -notin @(".crdownload", ".part") -and
                (-not $before.ContainsKey($_.FullName) -or $before[$_.FullName] -ne "$($_.LastWriteTimeUtc.Ticks):$($_.Length)")
            } |
            Sort-Object LastWriteTimeUtc -Descending |
            Select-Object -First 1
        if ($newFile) {
            Write-Output "SAVED|$($newFile.FullName)"
            exit 0
        }
    }

    if ($saveRequested) {
        try {
            $topLevel = [System.Windows.Automation.AutomationElement]::RootElement.FindAll(
                [System.Windows.Automation.TreeScope]::Children,
                [System.Windows.Automation.Condition]::TrueCondition
            )
            for ($j = 0; $j -lt $topLevel.Count; $j++) {
                $dialog = $topLevel.Item($j)
                if ($dialog.Current.Name -eq "Save As" -or $dialog.Current.Name -eq $saveAsChinese) {
                    [PublisherEdgeNative]::Enter([IntPtr]$dialog.Current.NativeWindowHandle)
                    Write-Output "TRIGGERED|viewer-save"
                    exit 0
                }
            }
        } catch {}
    }

    try { $handle = [IntPtr](Get-Process -Id $rootPid -ErrorAction Stop).MainWindowHandle } catch { $handle = [IntPtr]::Zero }
    if (-not $saveRequested -and $handle -ne [IntPtr]::Zero) {
        try {
            $root = [System.Windows.Automation.AutomationElement]::FromHandle($handle)
            $condition = New-Object System.Windows.Automation.PropertyCondition(
                [System.Windows.Automation.AutomationElement]::AutomationIdProperty,
                "save"
            )
            $button = $root.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $condition)
            if ($button) {
                # Edge can invalidate the element immediately after a valid click.
                $saveRequested = $true
                try { $button.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke() } catch {}
            }
        } catch {}
    }
    Start-Sleep -Milliseconds 500
}
Write-Output "ERROR|Direct Edge did not expose or save a PDF"
exit 1
