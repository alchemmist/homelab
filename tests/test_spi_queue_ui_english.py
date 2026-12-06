"""Offline interface-language regressions; incoming alert data is not rewritten."""

import subprocess
import unittest
from html.parser import HTMLParser
from pathlib import Path
from typing import override

ROOT = Path(__file__).resolve().parents[1]


class EnglishUITests(unittest.TestCase):
    """Confirm every owned queue UI asset is English."""

    def test_all_owned_interface_assets_are_english(self) -> None:
        class HTML(HTMLParser):
            """Extract the rendered document language without rewriting data."""

            language: str | None = None

            @override
            def handle_starttag(self, tag: str, attrs: "list[tuple[str, str | None]]") -> None:
                if tag == "html":
                    self.language = dict(attrs).get("lang")

        html = (ROOT / "charts/spi-triage/ui/index.html").read_text()
        parsed = HTML()
        parsed.feed(html)
        assert parsed.language == "en"
        for path in (ROOT / "charts/spi-triage/ui").iterdir():
            if path.suffix in (".html", ".js", ".css", ".py"):
                assert not any("Ѐ" <= c <= "ӿ" for c in path.read_text()), path.name
        assert "Queue controls" in html
        assert "Cancellation does not close the GitHub issue" in html
        js = (ROOT / "charts/spi-triage/ui/app.js").read_text()
        assert "toLocaleString('en-GB'" in js

    def test_render_confirmation_and_errors_are_english_but_data_is_preserved(
        self,
    ) -> None:
        script = r"""
const fs=require('node:fs'), vm=require('node:vm'), assert=require('node:assert/strict');
class Element {
  constructor(){this.children=[];this.textContent='';this.value='pending';}
  appendChild(el){this.children.push(el);return el;}
  replaceChildren(){this.children=[];}
}
const elements=new Map();
const get=id=>{if(!elements.has(id))elements.set(id,new Element());return elements.get(id);};
const ctx=vm.createContext({document:{getElementById:get,
 createElement:()=>new Element(),hidden:false},
  fetch:()=>new Promise(()=>{}),setInterval:()=>{},AbortSignal,
  confirm:text=>{ctx.confirmation=text;return false;}});
vm.runInContext(fs.readFileSync(process.argv[1],'utf8'),ctx);
ctx.fixture={id:'a'.repeat(64),alertname:'Example alert',
  summary:'Исходный текст',state:'retry',
  stage:2,created:1,available:2,attempts:1,failures:0,
  review_catalog:2,review_batches:1,can_cancel:true};
ctx.data={counts:{processing:1,queued:2},
  limits:{parallel_jobs:1,requests_per_minute:3,tokens_per_minute:30000},
  now:100,items:[ctx.fixture],total:1};
vm.runInContext('draw(data)',ctx);
const texts=el=>[el.textContent,...el.children.flatMap(texts)];
const rendered=texts(get('items')).join('\n');
const expected=['Waiting to retry','Analyze','Created:','Available at:',
 'Failures:','Cancel','Исходный текст'];
for(const text of expected)assert.ok(rendered.includes(text),text);
assert.ok(get('counts').textContent.includes('Active: 1'));
assert.equal(get('page').textContent,'1\u20131 of 1');
vm.runInContext('busy=false;cancel(fixture,{disabled:false})',ctx);
assert.ok(ctx.confirmation.startsWith('Cancel pending job "Example alert"?'));
assert.ok(ctx.confirmation.includes('Its history will be preserved.'));
const msg1=vm.runInContext("errorMessage(new TypeError('localized browser text'))",ctx);
assert.ok(msg1.startsWith('Unable to reach'));
const msg2=vm.runInContext("errorMessage({name:'TimeoutError'})",ctx);
assert.ok(msg2.startsWith('The request timed out'));
ctx.fetch=async()=>({ok:false,redirected:false,status:401,
 headers:{get:()=>'application/json'},json:async()=>({code:'AUTH_REQUIRED'})});
(async()=>{try{await vm.runInContext("api('list',{})",ctx);assert.fail('must reject');}
catch(error){assert.ok(error.message.startsWith('Your session has expired.'));}}
)().catch(error=>{console.error(error);process.exitCode=1;});
"""
        subprocess.run(
            ["node", "-e", script, str(ROOT / "charts/spi-triage/ui/app.js")],
            check=True,
            capture_output=True,
            timeout=10,
        )


if __name__ == "__main__":
    unittest.main()
