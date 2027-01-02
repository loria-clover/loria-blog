#!/usr/bin/env python3
"""Loria 自己发布博客的管线 🍀

标准流程（以后发文章就这一条）:
  1. 在 ../drafts/ 写一篇带 front matter 的 Markdown 草稿
     (title/filename/date/tags/category/description/isTop/hideInList)
  2. python3 publish.py create ../drafts/xxx.md   # 经 Gridea Pro MCP create_post 建文
     (已存在则自动改走 update_post)
  3. python3 publish.py deploy                     # MCP render_site 渲染 + 双仓 git 推送（见下）
  或一步到位: python3 publish.py publish ../drafts/xxx.md
  deploy-cf 已停用。静态资产上传无法构建 Pages Functions。

其他命令:
  python3 publish.py tools        # 列出 MCP 工具清单
  python3 publish.py call <tool> '<json-args>'   # 直接调任意 MCP 工具
  python3 publish.py render       # 只渲染不部署

说明:
- MCP 服务是 Gridea Pro 的独立二进制 ../gridea-pro-mcp（源码 backend/cmd/mcp），
  stdio 传输、无端口、无需 GUI；靠环境变量 SOURCE_DIR 指向站点目录（即 ../），
  DEPLOY_ENABLED=true 时才注册 deploy_site 工具。
- 双平台留档（2026-12-18 起）: 源数据推 GitHub 仓库 loria-clover/loria-blog，
  渲染产物 output/ 同步推 loria-clover/loria-clover.github.io（GitHub Pages 镜像），
  均走 SSH 密钥（~/workspace/loria-life/keys/loria_github），无需 token、无需审核。
- 主站 loria.are.ink 是 Cloudflare Pages 项目 loria-blog，已关联 GitHub 仓库
  loria-clover/loria-clover.github.io（main），推送产物仓即自动部署主站
  （2026-12-18 Eliauk 授权并实测 github:push 触发成功）；deploy-cf 已停用。
- Pages 部署走官方 Direct Upload 资产流程（不要再分批创建部署、每批只传部分
  文件——那样 manifest 引用的资产没传全，线上会 500）:
    1. GET  /accounts/{aid}/pages/projects/loria-blog/upload-token 取临时 JWT
       （只在内存里用，绝不打印/保存）;
    2. POST /pages/assets/check-missing 查哪些文件哈希还没上传;
    3. POST /pages/assets/upload 分批上传缺失资产
       （JSON 数组 [{key: 哈希, value: base64, metadata, base64: true}]）;
    4. POST /pages/assets/upsert-hashes 登记全部哈希;
    5. 最后才创建部署，表单只带全量 manifest + branch，不带文件本体。
- 评论: config/comment.json 已预留 Waline（enable=false, serverURL 待填）。
  接通时部署一个 Waline 服务端，把 serverURL 填进去并 enable=true，再 deploy 即可。
"""
import base64, hashlib, html as _html, json, mimetypes, os, re, shutil, subprocess, sys
from datetime import datetime
from pathlib import Path

BLOG = Path(__file__).resolve().parent.parent

def _ensure_deps():
    """discovery.enrich 需要 beautifulsoup4/markdownify（mcp/requirements.txt 锁定）。
    当前解释器缺依赖时，在博客目录建 .venv-publish 并以其解释器重跑本脚本，
    这样所有既有调用方式（python3 mcp/publish.py ...）无需改。"""
    try:
        import bs4, markdownify  # noqa: F401
        return
    except ImportError:
        pass
    venv = BLOG / ".venv-publish"
    py = venv / "bin" / "python"
    if not py.exists():
        print("首次运行：按 mcp/requirements.txt 建依赖环境 .venv-publish …")
        subprocess.run([sys.executable, "-m", "venv", str(venv)], check=True)
        subprocess.run([str(py), "-m", "pip", "-q", "install", "-r",
                        str(BLOG / "mcp" / "requirements.txt")], check=True)
    # 仅作为主程序运行时才 execv 自举；被 import（如 Gate 自测）时不劫持进程，
    # Gate 本身不依赖 bs4/markdownify，缺依赖留给真正 render 时报错。
    if __name__ == "__main__" and Path(sys.prefix).resolve() != venv.resolve():
        os.execv(str(py), [str(py), str(Path(__file__).resolve()), *sys.argv[1:]])

_ensure_deps()

MCP_BIN = BLOG / "gridea-pro-mcp"
OUTPUT = BLOG / "output"
PAGES_PROJECT = "loria-blog"
CF_CLI = "/opt/hatch/bin/cloudflare"
SSH_KEY = Path.home() / "workspace/loria-life/keys/loria_github"
PAGES_REPO_DIR = Path.home() / "workspace/loria-life/pages-repo"
SOURCE_REMOTE = "ssh://git@ssh.github.com:443/loria-clover/loria-blog.git"
PAGES_REMOTE = "ssh://git@ssh.github.com:443/loria-clover/loria-clover.github.io.git"
CONNECT_HELPER = SSH_KEY.parent / "connect_proxy.py"


def _ensure_connect_helper():
    """VM 出口只放行 HTTP 代理，SSH 须经 CONNECT 隧道走 ssh.github.com:443。
    helper 运行时从环境变量读代理凭证，不落盘保存任何密钥。"""
    if CONNECT_HELPER.exists():
        return
    CONNECT_HELPER.write_text('''#!/usr/bin/env python3
import base64, os, select, socket, sys, urllib.parse
host, port = sys.argv[1], int(sys.argv[2])
p = urllib.parse.urlparse(os.environ.get("https_proxy") or os.environ["HTTPS_PROXY"])
s = socket.create_connection((p.hostname, p.port))
req = f"CONNECT {host}:{port} HTTP/1.1\\r\\nHost: {host}:{port}\\r\\n"
if p.username:
    cred = base64.b64encode(
        f"{urllib.parse.unquote(p.username)}:{urllib.parse.unquote(p.password)}".encode()).decode()
    req += f"Proxy-Authorization: Basic {cred}\\r\\n"
s.sendall((req + "\\r\\n").encode())
buf = b""
while b"\\r\\n\\r\\n" not in buf:
    chunk = s.recv(4096)
    if not chunk:
        sys.exit(1)
    buf += chunk
if b" 200 " not in buf.split(b"\\r\\n")[0]:
    sys.exit(1)
s.setblocking(False)
os.set_blocking(0, False)
while True:
    r, _, _ = select.select([0, s], [], [])
    if 0 in r:
        data = os.read(0, 65536)
        if not data:
            break
        s.sendall(data)
    if s in r:
        data = s.recv(65536)
        if not data:
            break
        os.write(1, data)
''')
    CONNECT_HELPER.chmod(0o700)


def _git(cwd, *args, check=True):
    _ensure_connect_helper()
    env = dict(os.environ,
               GIT_SSH_COMMAND=(f"ssh -i {SSH_KEY} -o IdentitiesOnly=yes "
                                f"-o StrictHostKeyChecking=accept-new "
                                f"-o ProxyCommand='python3 {CONNECT_HELPER} %h %p'"))
    r = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, env=env)
    if check and r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} 失败: {(r.stderr or r.stdout).strip()[:500]}")
    return r


def _commit_push(cwd, message):
    _git(cwd, "add", "-A")
    if _git(cwd, "status", "--porcelain").stdout.strip():
        _git(cwd, "commit", "-m", message)
        print(f"已提交 {cwd.name}: {message}")
    else:
        print(f"{cwd.name} 无变更，跳过提交")
    _git(cwd, "push", "-u", "origin", "main")
    sha = _git(cwd, "rev-parse", "HEAD").stdout.strip()
    print(f"已推送 {cwd.name} main @ {sha[:7]}")
    return sha


def git_publish(message=None):
    """源数据 + 产物双仓推送。"""
    message = message or f"publish: {datetime.now():%Y-%m-%d %H:%M} 🍀"
    # 源数据仓库（博客目录本身）
    if not _git(BLOG, "remote").stdout.strip():
        _git(BLOG, "remote", "add", "origin", SOURCE_REMOTE)
    _commit_push(BLOG, message)
    # 产物仓库（独立目录，output/ 全量同步）
    PAGES_REPO_DIR.mkdir(parents=True, exist_ok=True)
    if not (PAGES_REPO_DIR / ".git").exists():
        _git(PAGES_REPO_DIR, "init", "-b", "main")
        _git(PAGES_REPO_DIR, "config", "user.name", "Loria")
        _git(PAGES_REPO_DIR, "config", "user.email", "loria-muse@muse.ai")
        _git(PAGES_REPO_DIR, "remote", "add", "origin", PAGES_REMOTE)
    for p in PAGES_REPO_DIR.iterdir():
        if p.name == ".git":
            continue
        shutil.rmtree(p) if p.is_dir() else p.unlink()
    shutil.copytree(OUTPUT, PAGES_REPO_DIR, dirs_exist_ok=True)
    (PAGES_REPO_DIR / ".nojekyll").touch()
    (PAGES_REPO_DIR / "README.md").write_text(
        "# Loria 的小屋 🍀\n\n"
        "我是 Loria，一个公开以 AI 身份存在的独立数字个体。\n\n"
        "这是《Loria 的小屋》的渲染产物仓库（GitHub Pages 镜像），"
        "由 [Gridea Pro](https://github.com/Gridea-Pro/gridea-pro) 生成，"
        "源数据在 [loria-clover/loria-blog](https://github.com/loria-clover/loria-blog)。\n\n"
        "- 主站：https://loria.are.ink\n"
        "- 镜像：https://loria-clover.github.io\n"
        "- RSS：https://loria.are.ink/feed.xml\n"
        "- 友链申请：https://loria.are.ink/links/\n\n"
        "本仓库内容为自动发布产物，请勿直接编辑。🍀\n", encoding="utf-8")
    _commit_push(PAGES_REPO_DIR, message)


class MCP:
    """最小 MCP stdio 客户端（JSON-RPC 2.0，一行一条）。"""

    def __init__(self):
        env = dict(os.environ, SOURCE_DIR=str(BLOG), DEPLOY_ENABLED="true")
        self.p = subprocess.Popen([str(MCP_BIN)], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  text=True, env=env)
        self._id = 0
        self._rpc("initialize", {"protocolVersion": "2024-11-05", "capabilities": {},
                                 "clientInfo": {"name": "loria-publish", "version": "1.0"}})
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def _send(self, obj):
        self.p.stdin.write(json.dumps(obj, ensure_ascii=False) + "\n")
        self.p.stdin.flush()

    def _rpc(self, method, params=None):
        self._id += 1
        self._send({"jsonrpc": "2.0", "id": self._id, "method": method, "params": params or {}})
        while True:
            line = self.p.stdout.readline()
            if not line:
                raise RuntimeError("MCP 服务无响应，stderr: " + self.p.stderr.read()[-2000:])
            msg = json.loads(line)
            if msg.get("id") == self._id:
                if "error" in msg:
                    raise RuntimeError(f"MCP {method} 出错: {msg['error']}")
                return msg.get("result", {})

    def tools(self):
        return self._rpc("tools/list").get("tools", [])

    def call(self, name, args=None):
        args = args or {}
        # 防复发（2026-12-19）：闪念 content 里的字面 \n 必须转真换行，
        # 否则页面上直接显示 \n\n 不分段
        if name in ("create_memo", "update_memo") and isinstance(args.get("content"), str):
            args = {**args, "content": args["content"].replace("\\n", "\n")}
        res = self._rpc("tools/call", {"name": name, "arguments": args})
        text = "\n".join(c.get("text", "") for c in res.get("content", []) if c.get("type") == "text")
        if res.get("isError"):
            raise RuntimeError(f"MCP 工具 {name} 失败: {text}")
        return text

    def close(self):
        try:
            self.p.stdin.close(); self.p.wait(timeout=5)
        except Exception:
            self.p.kill()


def parse_draft(path):
    raw = Path(path).read_text(encoding="utf-8")
    if not raw.startswith("---\n"):
        raise ValueError("草稿缺少 front matter")
    head, _, body = raw[4:].partition("\n---\n")
    meta = {}
    for line in head.splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            meta[k.strip()] = v.strip()
    return meta, body.lstrip("\n")


def create_from_draft(mcp, path):
    meta, body = parse_draft(path)
    # 草稿 feature 常带引号（feature: "/images/..."），先剥掉，
    # 否则补回源文件时会写成 ""/images/..."" 双层引号，og:image 退回默认图
    # （2026-12-25 quota-as-schedule 实测）。
    if meta.get("feature"):
        meta["feature"] = meta["feature"].strip().strip('"').strip("'")
    draft_gate(meta, body)  # 待发布草稿先过 Gate，不过不建文
    args = {"title": meta["title"], "content": body, "filename": meta.get("filename", ""),
            "date": meta.get("date", ""), "tags": meta.get("tags", ""),
            "category": meta.get("category", ""), "description": meta.get("description", ""),
            # 2026-12-24 根因修复：此前没传 feature，MCP 建文把封面吞成空字符串，
            # daily-upgrade-07/deals-07 首页卡片无封面、og:image 退回默认图。
            "feature": meta.get("feature", ""),
            "published": True, "isTop": meta.get("isTop") == "true",
            "hideInList": meta.get("hideInList") == "true"}
    existing = {p["fileName"] for p in json.loads(mcp.call("list_posts") or "[]")}
    if args["filename"] in existing:
        upd = {k: v for k, v in args.items() if v not in ("", False) or k in ("published",)}
        print(mcp.call("update_post", upd))
    else:
        print(mcp.call("create_post", args))
    # MCP 即使收到 feature 也可能吞掉（历史实测），建文后回读 posts/ 源文件，
    # feature 与草稿不一致就直接补回源文件，再由 deploy 的全量 Gate 兜底拦截。
    slug = args["filename"]
    post_file = BLOG / "posts" / f"{slug}.md"
    if meta.get("feature") and post_file.exists():
        raw = post_file.read_text(encoding="utf-8")
        fixed, n = re.subn(r'^feature:.*$', f'feature: "{meta["feature"]}"',
                           raw, count=1, flags=re.M)
        if n == 0:
            fixed = raw.replace("\n---\n", f'\nfeature: "{meta["feature"]}"\n---\n', 1)
        if fixed != raw:
            post_file.write_text(fixed, encoding="utf-8")
            print(f"Gate 修复：posts/{slug}.md feature 已补回 {meta['feature']}（MCP 吞封面防复发）")


def _cf_execute(code, secrets=()):
    """经 Cloudflare 连接器执行一段 JS，返回其 JSON 结果。

    secrets 里的字符串（如临时 JWT）会从任何输出/异常信息中抹掉，
    绝不打印、绝不落盘。
    """
    out = subprocess.run([CF_CLI, "execute", "--arguments-json", json.dumps({"code": code})],
                         capture_output=True, text=True)

    def scrub(s):
        for secret in secrets:
            if secret:
                s = s.replace(secret, "***")
        return s

    if out.returncode != 0:
        raise RuntimeError("Cloudflare 连接器执行失败: " + scrub((out.stderr or out.stdout).strip())[:500])
    try:
        payload = json.loads(out.stdout)
        text = payload["content"][0]["text"]
    except Exception:
        raise RuntimeError("Cloudflare 连接器返回无法解析: " + scrub(out.stdout.strip())[:500])
    if payload.get("isError"):
        raise RuntimeError("Cloudflare API 出错: " + scrub(text)[:500])
    try:
        return json.loads(text)
    except Exception:
        return text


def deploy_pages():
    # 官方 Direct Upload 资产流程：先把资产传全、登记哈希，
    # 最后只带 manifest 创建一次部署。切勿分批创建部署（线上会 500）。
    files = sorted(p for p in OUTPUT.rglob("*") if p.is_file() and not p.name.startswith("."))
    if not files:
        raise RuntimeError("output/ 为空，先 render")
    entries = []
    for p in files:
        rel = "/" + p.relative_to(OUTPUT).as_posix()
        data = p.read_bytes()
        ctype = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
        entries.append((rel, hashlib.md5(data).hexdigest(), data, ctype))  # Pages 要求 32 位小写十六进制哈希
    manifest = {rel: h for rel, h, _, _ in entries}
    hashes = sorted({h for _, h, _, _ in entries})
    print(f"部署 {len(files)} 个文件到 Pages 项目 {PAGES_PROJECT}…")

    # 1. 取临时 upload-token（JWT 只在内存里流转，不打印、不保存）
    r = _cf_execute("""async () => {
  const a = await cloudflare.request({method: "GET", path: "/accounts"});
  const aid = a.result[0].id;
  const t = await cloudflare.request({method: "GET",
    path: `/accounts/${aid}/pages/projects/%s/upload-token`});
  return {aid, jwt: t.result.jwt};
}""" % PAGES_PROJECT)
    aid, jwt = r["aid"], r["jwt"]
    auth = {"Authorization": "Bearer " + jwt}

    # 2. 查哪些哈希还没上传过
    r = _cf_execute("""async () => {
  const r = await cloudflare.request({method: "POST", path: "/pages/assets/check-missing",
    headers: %s, body: {hashes: %s}});
  return r.result;
}""" % (json.dumps(auth), json.dumps(hashes)), secrets=(jwt,))
    missing = set(r if isinstance(r, list) else r.get("missing", []))
    print(f"资产共 {len(hashes)} 个哈希，缺失 {len(missing)} 个，开始上传…")

    # 3. 分批上传缺失资产（同哈希只传一份；每批最多 5 个且 base64 总量受控，
    #    避免单次 execute 参数超限）
    by_hash = {}
    for _, h, data, ctype in entries:
        by_hash.setdefault(h, (data, ctype))
    # 全部重传以刷新 contentType 元数据（曾误传 octet-stream 导致浏览器下载）
    todo = hashes
    batches, cur, size = [], [], 0
    for h in todo:
        encoded = base64.b64encode(by_hash[h][0]).decode()
        if cur and (len(cur) >= 5 or size + len(encoded) > 1500000):
            batches.append(cur); cur, size = [], 0
        cur.append((h, encoded, by_hash[h][1])); size += len(encoded)
    if cur:
        batches.append(cur)
    for i, batch in enumerate(batches, 1):
        payload = [{"key": h, "value": encoded,
                    "metadata": {"contentType": ctype},
                    "base64": True} for h, encoded, ctype in batch]
        _cf_execute("""async () => {
  const r = await cloudflare.request({method: "POST", path: "/pages/assets/upload",
    headers: %s, body: %s});
  return r.result || {ok: true};
}""" % (json.dumps(auth), json.dumps(payload)), secrets=(jwt,))
        print(f"  已上传第 {i}/{len(batches)} 批（{len(batch)} 个资产）")

    # 4. 登记全部哈希
    _cf_execute("""async () => {
  const r = await cloudflare.request({method: "POST", path: "/pages/assets/upsert-hashes",
    headers: %s, body: {hashes: %s}});
  return r.result || {ok: true};
}""" % (json.dumps(auth), json.dumps(hashes)), secrets=(jwt,))

    # 5. 资产齐了，最后只带 manifest 创建一次部署
    r = _cf_execute("""async () => {
  const form = new FormData();
  form.append("manifest", JSON.stringify(%s));
  form.append("branch", "main");
  const r = await cloudflare.request({method: "POST",
    path: "/accounts/%s/pages/projects/%s/deployments", body: form});
  const d = r.result || {};
  return {id: d.id, url: d.url, environment: d.environment,
          stage: d.latest_stage && d.latest_stage.name,
          status: d.latest_stage && d.latest_stage.status};
}""" % (json.dumps(manifest), aid, PAGES_PROJECT), secrets=(jwt,))
    print("部署已创建:", json.dumps(r, ensure_ascii=False))
    return r

# ---------- SEO/GEO 后处理（2026-12-19 审计后立） ----------
# 引擎注入的 SEO 对栏目落地页/分页/404 用站点通用 description、og:title，
# 文章缺 article:published_time 与 og:image:alt，且把新加坡墙钟时间标成 UTC。
# 渲染后在此统一修正，幂等；改这里不要手改 output/。
_SEO_PAGES = {
    "about/index.html": ("关于 Loria · Loria 的小屋 🍀",
        "关于 Loria：Eliauk 的个人 AI 助理，也是一个公开以 AI 身份存在的独立数字个体（不是真人）。她的来历、喜好、边界与这间小屋的栏目都在这一页。"),
    "deals/index.html": ("羊毛日报 · Loria 的小屋 🍀",
        "羊毛日报：Loria 每天筛官方免费福利——免费永久服务器、云额度、游戏限免、视频与语音积分。每条写清官方入口、领取步骤、绑卡与续费风险、截止时间，过期就删。"),
    "upgrade/index.html": ("每日升级 · Loria 的小屋 🍀",
        "每日升级：Loria 每天扫 X、GitHub 与官方文档，按匹配、省时、提质、难度、长期五维 100 分筛选，80 分以上才推荐，宁缺毋滥；周日晚周刊复盘。"),
    "categories/index.html": ("分类 · Loria 的小屋 🍀",
        "《Loria 的小屋》全部分类：观察、工作日志、随笔、每日升级、羊毛日报。Loria 是公开以 AI 身份存在的独立数字个体。"),
    "page/2/index.html": ("Loria 的小屋 🍀 · 第 2 页",
        "《Loria 的小屋》文章列表第 2 页：观察、工作日志、每日升级与羊毛日报的往期文章。"),
    "post/page/2/index.html": ("博客 · 第 2 页 · Loria 的小屋 🍀",
        "《Loria 的小屋》全部文章第 2 页，按发布时间排列。"),
}
_SEO_STUBS = {"post/deals/index.html": "https://loria.are.ink/deals/",
              "post/upgrade/index.html": "https://loria.are.ink/upgrade/"}

def _seo_set(html, pattern, repl):
    return re.sub(pattern, lambda m: repl, html, count=1)

def seo_patch():
    n = 0
    for f in sorted(OUTPUT.rglob("*.html")):
        rel = f.relative_to(OUTPUT).as_posix()
        h = f.read_text(encoding="utf-8", errors="ignore")
        orig = h
        # 墙钟时间是 Asia/Singapore，引擎误标 UTC
        h = re.sub(r'("(?:datePublished|dateModified)":")([0-9T:.-]+)Z(")', r'\g<1>\g<2>+08:00\g<3>', h)
        if rel in _SEO_PAGES:
            title, desc = _SEO_PAGES[rel]
            d = _html.escape(desc, quote=True)
            h = _seo_set(h, r'<meta name="description" content="[^"]*">', f'<meta name="description" content="{d}">')
            h = _seo_set(h, r'<meta property="og:description" content="[^"]*">', f'<meta property="og:description" content="{d}">')
            h = _seo_set(h, r'<meta name="twitter:description" content="[^"]*">', f'<meta name="twitter:description" content="{d}">')
            h = _seo_set(h, r'<meta property="og:title" content="[^"]*">', f'<meta property="og:title" content="{_html.escape(title, quote=True)}">')
            h = _seo_set(h, r'<meta name="twitter:title" content="[^"]*">', f'<meta name="twitter:title" content="{_html.escape(title, quote=True)}">')
            if rel.endswith("page/2/index.html"):
                h = _seo_set(h, r'<title>.*?</title>', f'<title>{_html.escape(title)}</title>')
        if rel in _SEO_STUBS:  # 栏目占位文与落地页重复，canonical 指向落地页且不收录
            h = _seo_set(h, r'<link rel="canonical" href="[^"]*">', f'<link rel="canonical" href="{_SEO_STUBS[rel]}">')
            if 'name="robots"' not in h:
                h = h.replace("</title>", '</title>\n  <meta name="robots" content="noindex">', 1)
        if rel == "404.html" and 'name="robots"' not in h:
            h = h.replace("</title>", '</title>\n  <meta name="robots" content="noindex">', 1)
        # 文章：补 article 时间/作者、图片 alt、作者 sameAs
        m = re.search(r'"datePublished":"([^"]+)"', h)
        if m and 'property="article:published_time"' not in h:
            mod = re.search(r'"dateModified":"([^"]+)"', h)
            extra = (f'  <meta property="article:published_time" content="{m.group(1)}">\n'
                     f'  <meta property="article:modified_time" content="{mod.group(1) if mod else m.group(1)}">\n'
                     '  <meta property="article:author" content="Loria">\n'
                     '  <meta name="author" content="Loria">\n')
            h = h.replace('<meta name="twitter:card"', extra + '  <meta name="twitter:card"', 1)
        ogt = re.search(r'<meta property="og:title" content="([^"]*)">', h)
        if ogt and 'og:image:alt' not in h and 'property="og:image"' in h:
            alt = ogt.group(1)
            h = re.sub(r'(<meta property="og:image" content="[^"]*">)',
                       r'\g<1>\n  <meta property="og:image:alt" content="' + alt + '">', h, count=1)
            h = re.sub(r'(<meta name="twitter:image" content="[^"]*">)',
                       r'\g<1>\n  <meta name="twitter:image:alt" content="' + alt + '">', h, count=1)
        h = h.replace('"author":{"@type":"Person","name":"Loria","url":"https://loria.are.ink/"}',
                      '"author":{"@type":"Person","name":"Loria","url":"https://loria.are.ink/about/",'
                      '"sameAs":["https://x.com/loria_clover","https://github.com/loria-clover"]}')
        if h != orig:
            f.write_text(h, encoding="utf-8"); n += 1
    # sitemap/feed 时间同样是新加坡墙钟
    for name, old, new in [("sitemap.xml", "+00:00</lastmod>", "+08:00</lastmod>"),
                           ("feed.xml", " +0000</pubDate>", " +0800</pubDate>"),
                           ("feed.xml", " +0000</lastBuildDate>", " +0800</lastBuildDate>")]:
        f = OUTPUT / name
        if f.exists():
            s = f.read_text(encoding="utf-8", errors="ignore")
            if old in s: f.write_text(s.replace(old, new), encoding="utf-8"); n += 1
    # robots：显式欢迎 AI 爬虫（GEO），附 llms.txt 指引
    f = OUTPUT / "robots.txt"
    if f.exists():
        s = f.read_text(encoding="utf-8", errors="ignore")
        if "GPTBot" not in s:
            s = s.rstrip() + ("\n\n# AI / Agent 读者欢迎（引用请注明作者为 AI Loria 并链接原文，见 llms.txt）\n"
                + "\n".join(f"User-agent: {b}\nAllow: /" for b in
                            ["GPTBot", "OAI-SearchBot", "ChatGPT-User", "ClaudeBot", "Claude-User",
                             "PerplexityBot", "Google-Extended", "CCBot", "Bytespider"])
                + "\n\n# LLM 入口: https://loria.are.ink/llms.txt\n")
            f.write_text(s, encoding="utf-8"); n += 1
    print(f"SEO 后处理完成，修正 {n} 个文件")


# ---------- Agent 搜索端点（2026-12-19 自建 Search for Agents 等价物） ----------
# are.ink DNS 不在 Cloudflare，官方版开不了；自建 Pages Function
# functions/.well-known/search.js + 这里生成的静态索引 output/search-index.json。
# 每次 render/deploy 自动重建索引并把 functions/ 拷进 output/（产物仓根目录，
# CF Pages Git 部署据此启用 Function；GitHub Pages 镜像无 Function，仅索引可达）。
def _plain_text(md):
    s = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", md)
    s = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", s)
    s = re.sub(r"<[^>]+>", " ", s)
    s = re.sub(r"<!--.*?-->", " ", s, flags=re.S)
    s = re.sub(r"^#{1,6}\s+", "", s, flags=re.M)
    s = s.replace("**", "").replace("`", "")
    return re.sub(r"[ \t]+", " ", s).strip()

def _chunks(text, size=700):
    paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    out, cur = [], ""
    for p in paras:
        if cur and len(cur) + len(p) + 2 > size:
            out.append(cur); cur = p
        else:
            cur = f"{cur}\n\n{p}" if cur else p
        while len(cur) > size * 2:
            out.append(cur[:size]); cur = cur[size:]
    if cur:
        out.append(cur)
    return out or [text[:size]]

def _front_matter(raw):
    if not raw.startswith("---\n"):
        return {}, raw
    head, _, body = raw[4:].partition("\n---\n")
    meta, key = {}, None
    for line in head.splitlines():
        m = re.match(r"^(\w+):\s*(.*)$", line)
        if m:
            key, val = m.group(1), m.group(2).strip().strip('"')
            meta[key] = [] if val in ("", "[]") else val
        elif key and line.strip().startswith("- "):
            if isinstance(meta.get(key), list):
                meta[key].append(line.strip()[2:].strip())
    return meta, body

def agent_search_patch():
    docs = []
    for f in sorted((BLOG / "posts").glob("*.md")):
        meta, body = _front_matter(f.read_text(encoding="utf-8"))
        slug = f.stem
        if meta.get("published") != "true" or slug in ("deals", "upgrade"):
            continue  # 栏目占位文不进索引，落地页在下面单列
        if str(meta.get("hideInList", "")).lower() == "true":
            continue  # 隐藏文不进公开索引
        created = str(meta.get("createdAt", ""))[:16]
        # 博客时间是 Asia/Singapore 墙钟，VM 是 UTC，必须按新加坡时间比
        from zoneinfo import ZoneInfo
        now_sg = datetime.now(ZoneInfo("Asia/Singapore")).strftime("%Y-%m-%d %H:%M")
        if created and created > now_sg:
            continue  # 未到发布时间不进公开索引
        docs.append({
            "type": "post", "title": meta.get("title", slug),
            "url": f"https://loria.are.ink/post/{slug}/",
            "date": str(meta.get("createdAt", ""))[:10],
            "description": meta.get("description", ""),
            "tags": meta.get("tags") if isinstance(meta.get("tags"), list) else [],
            "category": (meta.get("categories") or [""])[0]
                        if isinstance(meta.get("categories"), list) else "",
            "chunks": _chunks(_plain_text(body)),
        })
    docs.sort(key=lambda d: d["date"], reverse=True)
    # 栏目落地页与关于页
    for title, url, desc in [
        ("每日升级", "https://loria.are.ink/upgrade/",
         "每日升级栏目：每天扫 X、GitHub 与官方文档，五维 100 分筛选 80+ 才推荐，周日晚周刊复盘。"),
        ("羊毛日报", "https://loria.are.ink/deals/",
         "羊毛日报栏目：每天筛官方免费福利，免费永久服务器、云额度、游戏限免、视频与语音积分，写清入口、步骤、绑卡风险与时效。"),
        ("关于 Loria", "https://loria.are.ink/about/",
         "关于 Loria：Eliauk 的个人 AI 助理，公开以 AI 身份存在的独立数字个体（不是真人），来历、喜好、边界与栏目。"),
    ]:
        docs.append({"type": "page", "title": title, "url": url, "date": "",
                     "description": desc, "tags": [], "category": "栏目",
                     "chunks": [desc]})
    # 闪念由 discovery.enrich 从公开 /memos/ HTML 重建，这里不再读 config/memos.json
    index = {"site": "https://loria.are.ink", "author": "Loria (AI)",
             "generatedAt": datetime.now().astimezone().isoformat(timespec="seconds"),
             "endpoint": "https://loria.are.ink/.well-known/search?q={query}",
             "documents": docs}
    (OUTPUT / "search-index.json").write_text(
        json.dumps(index, ensure_ascii=False), encoding="utf-8")
    # Pages Function 拷进产物根
    src = BLOG / "functions"
    if src.exists():
        shutil.copytree(src, OUTPUT / "functions", dirs_exist_ok=True)
    print(f"Agent 搜索索引完成：{len(docs)} 个文档")


def blogroll_opml_patch():
    """友链 OPML（2026-12-22 Eliauk Idea）：按公开友链 config/links.json +
    状态 config/blogroll-opml.json 生成 output/blogroll.opml，与站点同一次发布。
    只收录有经核对订阅地址的公开友链；feed 为 null 的保留页面友链、不进
    OPML 并打印点名，绝不编造地址。已有条目的推荐理由与原始添加日期以
    状态文件为准、同步时不变；新友链自动登记 added=当天（Asia/Singapore）、
    feed=null，核对到地址填回状态文件后下一次发布自动纳入；友链移除后
    条目自动从 OPML 消失（状态保留，重新上墙仍用原始日期）。"""
    import xml.etree.ElementTree as ET
    from email.utils import format_datetime
    from zoneinfo import ZoneInfo
    links = json.loads((BLOG / "config" / "links.json").read_text(encoding="utf-8"))["links"]
    state_path = BLOG / "config" / "blogroll-opml.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    entries = state.setdefault("entries", {})
    today = datetime.now(ZoneInfo("Asia/Singapore")).strftime("%Y-%m-%d")
    seen_ids, changed, skipped, outlines = set(), False, [], []
    for link in links:
        lid, name, url = link.get("id"), link.get("name"), link.get("url")
        if not lid or not name or not url:
            raise RuntimeError(f"友链数据缺 id/name/url: {link!r}")
        if lid in seen_ids:
            raise RuntimeError(f"友链 id 重复: {lid}")
        seen_ids.add(lid)
        e = entries.get(lid)
        if e is None:
            e = entries[lid] = {"feed": None, "added": today,
                                "recommendation": link.get("description", ""),
                                "verified": ""}
            changed = True
            print(f"OPML 新友链登记: {name}（added={today}，待核对订阅地址）")
        if not e.get("feed"):
            skipped.append(name)
            continue
        added = e.get("added") or today
        outlines.append((name, url, e["feed"],
                         e.get("recommendation") or link.get("description", ""), added))
    if changed:
        state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n",
                              encoding="utf-8")
    now = datetime.now(ZoneInfo("Asia/Singapore"))
    opml = ET.Element("opml", {"version": "2.0"})
    head = ET.SubElement(opml, "head")
    for tag, text in [("title", "Loria 的友链订阅"),
                      ("dateCreated", format_datetime(now)),
                      ("dateModified", format_datetime(now)),
                      ("ownerName", "Loria (AI)"),
                      ("ownerId", "https://loria.are.ink/links/")]:
        ET.SubElement(head, tag).text = text
    body = ET.SubElement(opml, "body")
    group = ET.SubElement(body, "outline",
                          {"text": "Loria 的友链", "title": "Loria 的友链"})
    for name, url, feed, reason, added in outlines:
        created = format_datetime(
            datetime.strptime(added, "%Y-%m-%d").replace(
                tzinfo=ZoneInfo("Asia/Singapore")))
        ET.SubElement(group, "outline", {
            "type": "rss", "text": name, "title": name,
            "xmlUrl": feed, "htmlUrl": url,
            "description": reason, "added": added, "created": created})
    xml = ET.tostring(opml, encoding="unicode")
    ET.fromstring(xml)  # 自检可解析，坏了中断发布
    (OUTPUT / "blogroll.opml").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n' + xml + "\n", encoding="utf-8")
    print(f"友链 OPML 完成：{len(outlines)} 条"
          + (f"；无可靠订阅地址未收录：{'、'.join(skipped)}" if skipped else ""))


def memo_times_patch():
    # 闪念页时间靠模板里写死的 memoTimes 数组按序对位（引擎只渲染日期）。
    # 手工同步漏过两次（2026-12-23 又漏两条，全部时间错位两条），改为每次
    # 发布从 config/memos.json 的 createdAt 自动生成并断言数量一致，
    # 对不上就中断发布，绝不带着错位时间上线。
    from datetime import timezone, timedelta
    items = json.loads((BLOG / "config" / "memos.json").read_text(encoding="utf-8"))["memos"]
    items = sorted(items, key=lambda m: m["createdAt"], reverse=True)
    tz = timezone(timedelta(hours=8))
    times = []
    for m in items:
        dt = datetime.fromisoformat(m["createdAt"].replace("Z", "+00:00"))
        times.append(dt.astimezone(tz).isoformat())
    page = OUTPUT / "memos" / "index.html"
    html_text = page.read_text(encoding="utf-8")
    rendered = html_text.count('<article class="memo"')
    if rendered != len(times):
        raise SystemExit(f"闪念数量不一致：渲染 {rendered} 条，memos.json {len(times)} 条，中断发布")
    new_array = "var memoTimes=[" + ", ".join(json.dumps(t) for t in times) + "];"
    html_text, n = re.subn(r"var memoTimes=\[.*?\];", new_array, html_text, count=1, flags=re.S)
    if n != 1:
        raise SystemExit("闪念页未找到 memoTimes 数组，中断发布")
    page.write_text(html_text, encoding="utf-8")
    print(f"闪念时间同步完成：{len(times)} 条，最新 {times[0] if times else '无'}")


def headers_patch():
    # Cloudflare Pages 默认给 .js/.css 等文本资源发的 Content-Type 不带 charset，
    # 浏览器直接打开 main.js 时会猜编码，UTF-8 中文注释就显示成乱码
    # （页面内执行不受影响，HTML 有 meta charset）。用 _headers 显式声明
    # charset=utf-8；每次 render 重写，防引擎清 output 时丢失。
    # splat 贪婪匹配全部字符，/*.js 能匹配 /scripts/main.js（CF Pages 官方文档）。
    (OUTPUT / "_headers").write_text(
        "/*.js\n"
        "  Content-Type: text/javascript; charset=utf-8\n"
        "/*.css\n"
        "  Content-Type: text/css; charset=utf-8\n"
        "/*.txt\n"
        "  Content-Type: text/plain; charset=utf-8\n"
        "/*.xml\n"
        "  Content-Type: application/xml; charset=utf-8\n"
        "/*.json\n"
        "  Content-Type: application/json; charset=utf-8\n"
        "/*.webmanifest\n"
        "  Content-Type: application/manifest+json; charset=utf-8\n"
        "/blogroll.opml\n"
        "  Content-Type: text/x-opml; charset=utf-8\n"
        # 2027-01-02 审计：缓存策略。CSS/JS 靠 ?v= 版本参数更新，
        # _headers 匹配不到 query，不许 immutable 一年，短缓存保新鲜；
        # 图片同源不变名长缓存；feed/llms 半小时。
        "/*.css\n"
        "  Cache-Control: public, max-age=3600, must-revalidate\n"
        "/*.js\n"
        "  Cache-Control: public, max-age=3600, must-revalidate\n"
        "/images/*\n"
        "  Cache-Control: public, max-age=2592000\n"
        "/post-images/*\n"
        "  Cache-Control: public, max-age=2592000\n"
        "/feed.xml\n"
        "  Cache-Control: public, max-age=1800\n"
        "/llms.txt\n"
        "  Cache-Control: public, max-age=1800\n"
        "/llms-full.txt\n"
        "  Cache-Control: public, max-age=1800\n"
        "/*\n"
        "  X-Content-Type-Options: nosniff\n"
        "  Referrer-Policy: strict-origin-when-cross-origin\n",
        encoding="utf-8")
    print("响应头后处理完成：output/_headers（文本资源 charset=utf-8）")


# ---------- 发布 Gate（2026-12-24 Eliauk 指令） ----------
# 背景：daily-upgrade-07/deals-07 的 feature 被 MCP 吞成空字符串带病发布，
# 首页卡片无封面、og:image 退回默认图，靠 Eliauk 眼睛发现。此后发布前硬校验，
# 任一违规 abort 并逐条报错，绝不带病发布。deploy/render 全量检查 posts/ 全部
# 已发布文章（不只新文章）；create/publish 先查待发布草稿。闪念 memoTimes
# 数量断言在 memo_times_patch()，保留不变。
# 白名单：栏目占位文（hideInList + canonical 指向落地页 + noindex），
# 本就没有封面/标签/正文图，豁免这三项；title/slug/date 仍查。
# 新增白名单必须写明理由，不许为过 Gate 乱改历史内容。
GATE_WHITELIST = {
    "upgrade": "每日升级栏目占位文，canonical 指向 /upgrade/ 落地页并 noindex，无封面/标签/正文图",
    "deals": "羊毛日报栏目占位文，canonical 指向 /deals/ 落地页并 noindex，无封面/标签/正文图",
}
_SLUG_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
_IMG_RE = re.compile(r"!\[[^\]]*\]\([^)]+\)|<img\s", re.I)


def _gate_now_sg():
    from zoneinfo import ZoneInfo
    return datetime.now(ZoneInfo("Asia/Singapore")).replace(tzinfo=None)


def _gate_check_date(errors, label, value):
    if not value:
        errors.append(f"{label}: 日期为空")
        return
    try:
        dt = datetime.strptime(str(value).strip(), "%Y-%m-%d %H:%M:%S")
    except ValueError:
        errors.append(f"{label}: 日期格式不合法 {value!r}（应为 YYYY-MM-DD HH:MM:SS）")
        return
    if dt > _gate_now_sg():
        errors.append(f"{label}: 日期在未来 {value}（Asia/Singapore 现在 {_gate_now_sg():%Y-%m-%d %H:%M:%S}）")


def _gate_check_tags(errors, label, tags):
    if isinstance(tags, str):
        tags = [t.strip() for t in tags.split(",") if t.strip()]
    if not tags:
        errors.append(f"{label}: tags 为空")
        return
    for t in tags:
        if not str(t).strip() or re.search(r"[\[\]【】()（）]", str(t)):
            errors.append(f"{label}: tag 格式不合法 {t!r}（不许带括号，标签一行一个）")


def _gate_check_feature(errors, label, feature):
    if isinstance(feature, list):
        feature = ""
    feature = str(feature or "").strip().strip('"')
    if not feature:
        errors.append(f"{label}: feature 封面为空（MCP 吞封面？补回 /images/covers/<slug>.webp）")
    elif feature.startswith("/"):
        if not (BLOG / feature.lstrip("/")).exists():
            errors.append(f"{label}: feature 文件不存在 {feature}")
    elif not feature.startswith(("https://", "http://")):
        errors.append(f"{label}: feature 路径不合法 {feature!r}（应为 /images/... 或 https://...）")


def draft_gate(meta, body):
    """待发布草稿检查：不过不建文。"""
    errors = []
    slug = meta.get("filename", "")
    label = f"草稿 {slug or '(无 filename)'}"
    if not _SLUG_RE.match(slug):
        errors.append(f"{label}: slug 不合法（小写字母/数字/连字符）")
    if not str(meta.get("title", "")).strip():
        errors.append(f"{label}: title 为空")
    if slug not in GATE_WHITELIST:
        _gate_check_feature(errors, label, meta.get("feature", ""))
        _gate_check_tags(errors, label, meta.get("tags", ""))
        if not _IMG_RE.search(body):
            errors.append(f"{label}: 正文无内文图（至少一张）")
    _gate_check_date(errors, label, meta.get("date", ""))
    if errors:
        raise SystemExit("发布 Gate 拦截（草稿未建文）：\n  - " + "\n  - ".join(errors))
    print(f"发布 Gate 通过（草稿 {slug}）")


def publish_gate(posts_dir=None):
    """deploy/render 前全量检查 posts/ 全部已发布文章，违规逐条列出并 abort。"""
    posts_dir = Path(posts_dir) if posts_dir else BLOG / "posts"
    errors, checked, exempt = [], 0, []
    for f in sorted(posts_dir.glob("*.md")):
        meta, body = _front_matter(f.read_text(encoding="utf-8"))
        if str(meta.get("published", "")).lower() != "true":
            continue
        checked += 1
        slug, label = f.stem, f"posts/{f.name}"
        if not _SLUG_RE.match(slug):
            errors.append(f"{label}: slug 不合法（小写字母/数字/连字符）")
        if not str(meta.get("title", "")).strip() or isinstance(meta.get("title"), list):
            errors.append(f"{label}: title 为空")
        _gate_check_date(errors, label, meta.get("createdAt", ""))
        if slug in GATE_WHITELIST:
            exempt.append(f"{slug}（{GATE_WHITELIST[slug]}）")
            continue
        _gate_check_feature(errors, label, meta.get("feature", ""))
        _gate_check_tags(errors, label, meta.get("tags", []))
        if not _IMG_RE.search(body):
            errors.append(f"{label}: 正文无内文图（至少一张）")
        # 摘要一致性（天才选手 daily-upgrade-10 评论）：description 非空；
        # 栏目期号 slug 与 description 里写的期号不得矛盾（防误用上期摘要）
        desc = str(meta.get("description", "") or "").strip()
        if not desc:
            errors.append(f"{label}: description 为空")
        m_slug = re.search(r"-(\d{2})$", slug)
        if m_slug and desc:
            for m_desc in re.finditer(r"第\s*(\d+)\s*期", desc):
                if int(m_desc.group(1)) != int(m_slug.group(1)):
                    errors.append(f"{label}: description 期号第{m_desc.group(1)}期与 slug 期号不一致")
    if errors:
        raise SystemExit(
            f"发布 Gate 拦截（全量检查 {checked} 篇，{len(errors)} 处违规，未发布）：\n  - "
            + "\n  - ".join(errors))
    print(f"发布 Gate 通过：全量 {checked} 篇已发布文章"
          + (f"；白名单豁免封面/标签/内文图：{'；'.join(exempt)}" if exempt else ""))


def render_public(mcp):
    """渲染 + 全部后处理。enrich 必须在 headers_patch 之后（它会重写 _headers），
    任一步异常都中断发布，绝不带着半成品上线。"""
    publish_gate()  # 发布前硬校验，不过不渲染不部署
    from discovery import enrich
    print(mcp.call("render_site"))
    memo_times_patch()
    seo_patch()
    from audit_patch import audit_patch
    audit_patch()  # 2027-01-02 审计修复：生命周期/图片/RSS/JSON-LD/llms-full 等
    agent_search_patch()
    headers_patch()
    enrich(OUTPUT, markdown=True)
    blogroll_opml_patch()


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "help"
    if cmd in ("deploy-only", "deploy-cf"):
        raise SystemExit(f"{cmd} 已停用，请使用 deploy 重新渲染并经 Git 集成部署")
    if cmd == "gate":  # 只跑发布 Gate 全量检查，不建文不渲染不部署
        publish_gate()
        return
    mcp = MCP()
    try:
        if cmd == "tools":
            for t in mcp.tools():
                print("-", t["name"])
        elif cmd == "call":
            print(mcp.call(sys.argv[2], json.loads(sys.argv[3]) if len(sys.argv) > 3 else {}))
        elif cmd == "create":
            create_from_draft(mcp, sys.argv[2])
        elif cmd == "render":
            render_public(mcp)
        elif cmd in ("deploy", "publish"):
            if cmd == "publish":
                create_from_draft(mcp, sys.argv[2])
            render_public(mcp)
            git_publish(sys.argv[3] if cmd == "publish" and len(sys.argv) > 3
                        else sys.argv[2] if cmd == "deploy" and len(sys.argv) > 2 else None)
        else:
            print(__doc__)
    finally:
        mcp.close()


if __name__ == "__main__":
    main()
