import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import vm from "node:vm";

const source = (await readFile(new URL("../app/ui/app.js", import.meta.url), "utf8")).replace(/\r\n/g, "\n");
const escapeCode = source.slice(source.indexOf("  const esc ="), source.indexOf("  const S ="));
const markdownRenderer = source.slice(source.indexOf("  function inline("), source.indexOf("  function plainText("));
const contentRenderer = source.slice(
  source.indexOf("  function renderContentBody("),
  source.indexOf("  function contentLoadTargetIsCurrent("),
);

test("renders consecutive article citations and preserves the source list button", () => {
  const article = { setAttribute() {} };
  const element = { firstChild: {}, dataset: {} };
  const noop = () => {};
  vm.runInNewContext([escapeCode, markdownRenderer, contentRenderer, "renderContentBody()"].join("\n"), {
    S: {
      versions: [],
      markdown: "Claim[[source:1]][[source:2]][[source:3]].\n\n- Source [[article-source:2]]",
      articleSources: [{ content_id: 'first"&' }, { content_id: "second" }],
    },
    $: (selector) => selector === "#doc-article" ? article : element,
    fmtDate: noop,
    renderResummarizeStatus: noop,
    renderDocPropertyEditor: noop,
    platformLabel: noop,
    contentDurationLabel: noop,
    renderOutline: noop,
    renderDocPager: noop,
  });

  assert.match(article.innerHTML, /Claim<sup><button class="answer__sources" type="button" data-act="source-open" data-arg="first&quot;&amp;"[^>]*>1<\/button><\/sup><sup><button class="answer__sources" type="button" data-act="source-open" data-arg="second"[^>]*>2<\/button><\/sup>\./);
  assert.match(article.innerHTML, /<button class="link-btn link-btn--primary" type="button" data-act="source-open" data-arg="second">[^<]+<\/button>/);
  assert.doesNotMatch(article.innerHTML, /\[\[(?:article-)?source:/);
});
