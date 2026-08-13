/* global chrome */

const requestedDownloads = new Set();
const CHALLENGE_TITLE = /请稍候|安全验证|just a moment|cloudflare|checking your browser/i;

function isAcsPdfUrl(rawUrl) {
  try {
    const url = new URL(rawUrl);
    const path = url.pathname.toLowerCase();
    return url.hostname.toLowerCase() === "pubs.acs.org" && (
      /\/doi\/(?:e?pdf)\//.test(path)
      || path.includes("/article-pdf/")
      || path.endsWith(".pdf")
    );
  } catch {
    return false;
  }
}

function maybeDownload(tab) {
  const url = tab?.url || "";
  if (!isAcsPdfUrl(url) || tab.status !== "complete" || CHALLENGE_TITLE.test(tab.title || "")) return;
  const key = url.split("#", 1)[0];
  if (requestedDownloads.has(key)) return;
  requestedDownloads.add(key);
  chrome.downloads.download(
    { url: key, saveAs: false, conflictAction: "uniquify" },
    () => { if (chrome.runtime.lastError) requestedDownloads.delete(key); },
  );
}

chrome.tabs.onUpdated.addListener((_tabId, _changeInfo, tab) => maybeDownload(tab));
chrome.runtime.onInstalled.addListener(() => chrome.tabs.query({}, (tabs) => tabs.forEach(maybeDownload)));

if (chrome.declarativeNetRequest?.onRuleMatchedDebug) {
  chrome.declarativeNetRequest.onRuleMatchedDebug.addListener(({ request }) => {
    if (request.tabId < 0) return;
    chrome.action.setBadgeBackgroundColor({ tabId: request.tabId, color: "#0b6b50" });
    chrome.action.setBadgeText({ tabId: request.tabId, text: "DL" });
  });
}
