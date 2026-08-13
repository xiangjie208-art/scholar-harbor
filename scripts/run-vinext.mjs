import { spawnSync } from "node:child_process";

const env = { ...process.env };
for (const name of ["HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"]) {
  delete env[name];
}
env.NO_PROXY = "127.0.0.1,localhost";
env.no_proxy = env.NO_PROXY;
env.WRANGLER_LOG_PATH ??= ".wrangler/wrangler.log";

const executable = process.platform === "win32" ? "vinext.cmd" : "vinext";
const result = spawnSync(executable, process.argv.slice(2), {
  env,
  stdio: "inherit",
  shell: process.platform === "win32",
});

if (result.error) {
  console.error(result.error.message);
  process.exit(1);
}
process.exit(result.status ?? 1);
