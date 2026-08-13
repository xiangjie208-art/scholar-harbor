import assert from "node:assert/strict";
import fs from "node:fs";
import test from "node:test";
import vm from "node:vm";

const source = fs.readFileSync(new URL("../edge-extension/background.js", import.meta.url), "utf8");
const chrome = {
  downloads: { download() {} },
  tabs: { onUpdated: { addListener() {} }, query() {} },
  runtime: {
    onInstalled: { addListener() {} },
  },
  declarativeNetRequest: { onRuleMatchedDebug: { addListener() {} } },
  action: { setBadgeBackgroundColor() {}, setBadgeText() {} },
};
const context = vm.createContext({ chrome, URL, Set });
vm.runInContext(source, context);

test("recognizes ACS legacy and new-platform PDF URLs", () => {
  assert.equal(context.isAcsPdfUrl("https://pubs.acs.org/doi/pdf/10.1021/acs.langmuir.7b03163"), true);
  assert.equal(context.isAcsPdfUrl("https://pubs.acs.org/aaimck/article-pdf/16/28/37131/11566125/am4c03282.pdf"), true);
  assert.equal(context.isAcsPdfUrl("https://pubs.acs.org/files/paper.pdf?download=1"), true);
  assert.equal(context.isAcsPdfUrl("https://example.com/article-pdf/paper.pdf"), false);
});

test("declares attachment rules only for verified ACS browser navigations", () => {
  const rules = JSON.parse(fs.readFileSync(new URL("../edge-extension/rules.json", import.meta.url), "utf8"));
  assert.equal(rules.length, 3);
  for (const rule of rules) {
    assert.deepEqual(rule.condition.resourceTypes, ["main_frame"]);
    assert.equal(rule.action.type, "modifyHeaders");
    assert.equal(rule.action.responseHeaders[0].header, "Content-Disposition");
    assert.equal(rule.action.responseHeaders[0].value, "attachment");
  }
  assert.match(rules[0].condition.urlFilter, /article-pdf/);
});
