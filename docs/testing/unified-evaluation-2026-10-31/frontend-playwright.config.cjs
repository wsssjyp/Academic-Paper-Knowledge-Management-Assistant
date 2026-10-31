const { defineConfig, devices } = require("D:\\pycharm\\projects\\\u8bba\u6587\u52a9\u624b\\web\\node_modules\\@playwright\\test");
module.exports = defineConfig({
  "testDir": "D:\\pycharm\\projects\\论文助手\\docs\\testing\\unified-evaluation-2026-10-31\\frontend-app\\e2e",
  "testMatch": [
    "intent-recognition.spec.ts",
    "context-management.spec.ts",
    "research-process.spec.ts",
    "phase23-chat.spec.ts",
    "phase23-draft.spec.ts",
    "phase26-memory.spec.ts"
  ],
  "grepInvert": "sync diagnostics show actual pending and degraded state; layout fits three viewport widths",
  "timeout": 30000,
  "globalTimeout": 600000,
  "workers": 1,
  "retries": 0,
  "outputDir": "D:\\pycharm\\projects\\论文助手\\docs\\testing\\unified-evaluation-2026-10-31\\frontend-artifacts\\results",
  "reporter": [
    [
      "json",
      {
        "outputFile": "D:\\pycharm\\projects\\论文助手\\docs\\testing\\unified-evaluation-2026-10-31\\frontend-playwright.json"
      }
    ],
    [
      "line"
    ]
  ],
  "use": {
    "baseURL": "http://127.0.0.1:28580",
    "trace": "retain-on-failure",
    "channel": "msedge"
  },
  "webServer": {
    "command": "node \"D:\\\\pycharm\\\\projects\\\\\\u8bba\\u6587\\u52a9\\u624b\\\\docs\\\\testing\\\\unified-evaluation-2026-10-31\\\\frontend-app\\\\node_modules\\\\next\\\\dist\\\\bin\\\\next\" dev -H 127.0.0.1 -p 28580",
    "cwd": "D:\\pycharm\\projects\\论文助手\\docs\\testing\\unified-evaluation-2026-10-31\\frontend-app",
    "url": "http://127.0.0.1:28580",
    "reuseExistingServer": false,
    "timeout": 180000
  }
});
module.exports.grepInvert = new RegExp(module.exports.grepInvert);
module.exports.webServer.command = "node node_modules/next/dist/bin/next dev -H 127.0.0.1 -p 28580";
