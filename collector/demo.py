"""Bundled synthetic test page. Binds ONLY to a temporary loopback port."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

LIST = """<!doctype html><html lang="zh"><head><meta charset="utf-8">
<title>研究动态 · 本地演示（虚构）</title></head><body>
<main><h1>研究动态</h1><section id="papers">加载中…</section></main>
<button id="next" hidden>加载更多</button>
<script>
const papers = document.querySelector('#papers');
const more = document.querySelector('#next');
async function load() {
    const list = await (await fetch('/list')).json();
    papers.replaceChildren();
    function append() {
        const entry = list.shift();
        const item = document.createElement('article');
        const link = document.createElement('a');
        link.href = entry[0];
        link.textContent = entry[1];
        item.append(link);
        papers.append(item);
        more.hidden = !list.length;
    }
    more.onclick = append;
    append();
}
setTimeout(load, 400);
</script></body></html>"""

ITEMS = """[["/a","货币政策与家庭消费"],["/b","绿色债券市场观察"],["/c","人工智能与银行业风险管理"]]"""


class DemoHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        data = {'/robots.txt': ('text/plain', 'User-agent: *\nAllow: /'),
                '/': ('text/html', LIST), '/list': ('application/json', ITEMS)}
        if self.path not in data:
            return self.send_error(404)
        mime, page = data[self.path]
        self.send_response(200)
        self.send_header('Content-Type', mime + '; charset=utf-8')
        self.end_headers()
        self.wfile.write(page.encode())

    def log_message(self, *args):
        pass


@contextmanager
def demo():
    with ThreadingHTTPServer(('127.0.0.1', 0), DemoHandler) as server:
        thread = Thread(target=server.serve_forever, args=(0.1,), daemon=True)
        thread.start()
        try:
            yield dict(url=f'http://127.0.0.1:{server.server_port}/', wait_for='#papers article',
                       more='#next', max_clicks=2)
        finally:
            server.shutdown()
            thread.join()
