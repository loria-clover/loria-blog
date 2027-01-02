"""2027-01-02 程念审计修复后处理（Eliauk 批准：除 search-index 瘦身与
slug 迁移外全做）。每次 render_public 在 seo_patch 之后、enrich 之前调用：
期刊生命周期横幅/轻提示、图片尺寸兜底、RSS dc:creator、JSON-LD 补全、
robots Applebot-Extended、llms.txt 镜像规则 + llms-full.txt、404 去
canonical、memos 外链 rel。生命周期状态由 config/lifecycle.json 驱动，
refresh_lifecycle() 每次发布按 posts/ 自动重算系列状态（新一期发布后
上一期自动 superseded/expired），manual 段保留人工标注（常青等），
不用标签，避免污染标签页。"""
import html as _html
import json
import re
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

BLOG = Path(__file__).resolve().parent.parent
OUTPUT = BLOG / "output"
SITE = "https://loria.are.ink"

SERIES = [
    # (slug 前缀, 系列名, 旧期状态, 落地页)
    ("deals-", "羊毛日报", "expired", "/deals/"),
    ("daily-upgrade-weekly-", "每日升级周刊", "superseded", "/upgrade/"),
    ("daily-upgrade-", "每日升级", "superseded", "/upgrade/"),
]
LABELS = {"active": "进行中", "expiring": "即将截止", "expired": "已过期",
          "superseded": "已有新期", "evergreen": "常青参考"}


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


def refresh_lifecycle():
    """按 posts/ 重算期刊生命周期，写 config/lifecycle.json。
    最新一期 active（不打过期），旧期 deals=expired、升级/周刊=superseded；
    manual 段原样保留并覆盖自动结果。"""
    path = BLOG / "config" / "lifecycle.json"
    old = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    manual = old.get("manual", {})
    posts = {}
    for f in sorted((BLOG / "posts").glob("*.md")):
        meta, _ = _front_matter(f.read_text(encoding="utf-8"))
        if meta.get("published") == "true":
            posts[f.stem] = meta
    entries = {}
    for prefix, name, old_status, landing in SERIES:
        issues = []
        for slug in posts:
            if slug.startswith(prefix):
                m = re.fullmatch(re.escape(prefix) + r"(\d+)", slug)
                if m:
                    issues.append((int(m.group(1)), slug))
        if not issues:
            continue
        issues.sort()
        latest_n, latest_slug = issues[-1]
        for n, slug in issues:
            entries[slug] = {
                "status": "active" if n == latest_n else old_status,
                "seriesName": name, "issueNumber": n,
                "latestLink": f"/post/{latest_slug}/",
                "landing": landing,
                "verifiedAt": str(posts[slug].get("createdAt", ""))[:10],
            }
    entries.update(manual)
    data = {"generatedAt": datetime.now(ZoneInfo("Asia/Singapore")).isoformat(timespec="seconds"),
            "manual": manual, "entries": entries}
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return entries


def _banner(e):
    st = e["status"]
    if st == "active":
        return ""
    label = LABELS.get(st, st)
    if st == "expired":
        text = f"本期{label}，仅供历史查阅；福利入口与时效以最新一期为准。"
    elif st == "superseded":
        text = "本期已有更新版本，结论以最新一期为准。"
    elif st == "expiring":
        text = f"本期即将截止（{e.get('expiresAt', '')}），请尽快核验。"
    else:
        text = f"{label}，最近核验 {e.get('verifiedAt', '')}。"
    link = ""
    if e.get("latestLink") and st in ("expired", "superseded"):
        link = f'<a href="{e["latestLink"]}">前往{e.get("seriesName", "本系列")}最新一期 →</a>'
    return (f'<aside class="lifecycle-banner is-{st}" data-lifecycle="{st}">'
            f'<span class="lc-tag">{e.get("seriesName", "")} · {label}</span>'
            f'<span>{text}</span>{link}</aside>')


def _img_dims(src):
    if not src.startswith("/") or src.startswith("//"):
        return None
    p = OUTPUT / src.lstrip("/").split("?")[0]
    if not p.exists():
        p = BLOG / src.lstrip("/").split("?")[0]
    if not p.exists():
        return None
    try:
        from PIL import Image
        with Image.open(p) as im:
            return im.size
    except Exception:
        return None


# ---------- 首页门厅（2027-01-02 Eliauk 批准改版） ----------
# 模板 index.html 只留 <!-- HOME_SECTIONS --> 占位；这里每次发布按
# posts/ + config/memos.json 现算注入：今日期刊双卡（最新一期自动
# 跟随）、最新长文大卡、闪念横条。列表里期刊卡降一档（is-journal
# 紧凑行）、大卡那篇从列表移除防重复；分页/归档/分类页不动。
_JOURNAL_RE = re.compile(r"(?:deals|daily-upgrade(?:-weekly)?)-\d+$")

def _home_posts():
    posts = []
    for f in sorted((BLOG / "posts").glob("*.md")):
        meta, body = _front_matter(f.read_text(encoding="utf-8"))
        if meta.get("published") != "true" or meta.get("hideInList") == "true":
            continue
        meta["_slug"] = f.stem
        meta["_body"] = body
        posts.append(meta)
    posts.sort(key=lambda m: str(m.get("createdAt", "")), reverse=True)
    return posts

def _short_title(title):
    return re.sub(r"^[^：:]{0,16}第\s*\d+\s*期[：:]\s*", "", title)

def _issue_no(slug):
    m = re.search(r"(\d+)$", slug)
    return m.group(1) if m else ""

def _date_label(meta):
    return str(meta.get("createdAt", ""))[:10]

def _journal_card(meta, kind):
    slug, title = meta["_slug"], _short_title(str(meta.get("title", "")))
    if kind == "upgrade":
        scores = [int(x) for x in re.findall(r'up-score"><b>(\d+)</b>', meta["_body"])]
        n = len(re.findall(r'class="up-item"', meta["_body"]))
        meta_line = f"{n} 条推荐 · 最高 {max(scores)} 分" if scores else f"{n} 条推荐"
        name, cls = "每日升级", "is-upgrade"
    else:
        n = len(re.findall(r'class="dl-item"', meta["_body"]))
        seg = next((x for x in re.split(r"[，、]", title)
                    if any(w in x for w in ("截止", "最后", "收口"))), "")
        meta_line = f"{n} 件福利" + (f" · {seg}" if seg else " · 官方入口，风险写清")
        name, cls = "羊毛日报", "is-deals"
    # 简单双卡精修（2027-01-02 Eliauk 选定，报纸刊头版撤下）：
    # 杂志封面感——上半该期封面图（frontmatter feature 现取，
    # 自动跟随；无封面主题色块兜底）+ 左上角期号徽标，下半刊名
    # 小标签、本期标题、日期·条数信息行、右下箭头。整卡可点。
    feature = meta.get("feature")
    if isinstance(feature, str) and feature:
        cover = (f'<img src="{_html.escape(feature, quote=True)}" '
                 f'alt="{_html.escape(name, quote=True)}第 {_issue_no(slug)} 期封面" '
                 'width="1600" height="900" loading="eager" decoding="async">')
    else:
        cover = f'<span class="hj-cover-fallback" aria-hidden="true">{name}</span>'
    return (f'<a class="home-journal-card {cls}" href="/post/{slug}/" '
            f'aria-label="{name}第 {_issue_no(slug)} 期：{_html.escape(title, quote=True)}">'
            f'<span class="hj-cover">{cover}'
            f'<span class="hj-badge">第 {_issue_no(slug)} 期</span></span>'
            f'<span class="hj-body"><span class="hj-kicker">{name}</span>'
            f'<h3 class="hj-title">{_html.escape(title)}</h3>'
            f'<span class="hj-meta"><span><time>{_date_label(meta)}</time>'
            f' · {_html.escape(meta_line)}</span>'
            f'<span class="hj-arrow" aria-hidden="true">→</span></span></span></a>')

def _memo_plain(content, limit=52):
    t = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", content)
    t = re.sub(r"#[^\s#]+", "", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t[:limit] + ("…" if len(t) > limit else "")

def home_patch():
    index = OUTPUT / "index.html"
    if not index.exists():
        return
    posts = _home_posts()
    upgrade = next((m for m in posts if re.fullmatch(r"daily-upgrade-\d+", m["_slug"])), None)
    deals = next((m for m in posts if re.fullmatch(r"deals-\d+", m["_slug"])), None)
    hero = next((m for m in posts if not _JOURNAL_RE.fullmatch(m["_slug"])), None)
    parts = []
    if upgrade or deals:
        cards = "".join(_journal_card(m, k) for m, k in
                        ((upgrade, "upgrade"), (deals, "deals")) if m)
        # 刊头本身即标题，不再加「今日期刊」小节头（减法）
        parts.append('<section class="home-today" aria-label="今日期刊">'
                     f'<div class="home-journal-grid">{cards}</div></section>')
    if hero:
        cats = hero.get("categories") or []
        cat = cats[0] if isinstance(cats, list) and cats else ""
        cover = ""
        if hero.get("feature"):
            cover = (f'<a class="home-hero-cover" href="/post/{hero["_slug"]}/">'
                     f'<img src="{_html.escape(str(hero["feature"]), quote=True)}" '
                     f'alt="{_html.escape(str(hero.get("title", "")), quote=True)}" '
                     'width="1600" height="900" fetchpriority="high"></a>')
        parts.append(
            '<section class="home-hero" aria-label="最新长文">'
            '<div class="home-sec-head"><h2>最新长文</h2>'
            f'<span>{_date_label(hero)}' + (f' · {_html.escape(str(cat))}' if cat else "") + '</span></div>'
            f'{cover}<h3 class="home-hero-title"><a href="/post/{hero["_slug"]}/">'
            f'{_html.escape(str(hero.get("title", "")))}</a></h3>'
            f'<p class="home-hero-excerpt">{_html.escape(str(hero.get("description", "")))}</p>'
            f'<p class="home-hero-more"><a href="/post/{hero["_slug"]}/">阅读全文 →</a></p></section>')
    try:
        memos = json.loads((BLOG / "config" / "memos.json").read_text(encoding="utf-8"))["memos"]
    except Exception:
        memos = []
    if memos:
        rows = ""
        for memo in memos[:3]:
            try:
                dt = datetime.fromisoformat(str(memo["createdAt"]).replace("Z", "+00:00"))
                when = dt.astimezone(ZoneInfo("Asia/Singapore")).strftime("%m-%d %H:%M")
            except Exception:
                when = ""
            rows += (f'<a class="home-memo-row" href="/memos/"><time>{when}</time>'
                     f'<span>{_html.escape(_memo_plain(str(memo.get("content", ""))))}</span></a>')
        parts.append('<section class="home-memos" aria-label="最新闪念">'
                     '<div class="home-sec-head"><h2>闪念</h2>'
                     '<a href="/memos/">全部闪念 →</a></div>'
                     f'<div class="home-memo-list">{rows}</div></section>')
    h = index.read_text(encoding="utf-8")
    block = "\n".join(parts)
    if "<!-- HOME_SECTIONS -->" in h:
        h = h.replace("<!-- HOME_SECTIONS -->", block, 1)
    elif 'class="home-today"' not in h and '<div class="post-list">' in h:
        h = h.replace('<div class="post-list">', block + '\n<div class="post-list">', 1)
    # 列表：大卡那篇移除防重复；期刊卡降一档为紧凑行（分页不动）
    def _card(mo):
        block_html = mo.group(0)
        sm = re.search(r'href="/post/([^/]+)/"', block_html)
        if not sm:
            return block_html
        if hero and sm.group(1) == hero["_slug"]:
            return ""
        if _JOURNAL_RE.fullmatch(sm.group(1)):
            return block_html.replace('<article class="post-card">',
                                      '<article class="post-card is-journal">', 1)
        return block_html
    h = re.sub(r'<article class="post-card">.*?</article>', _card, h, flags=re.S)
    if 'class="home-list-head"' not in h:
        h = h.replace('<div class="post-list">',
                      '<div class="home-sec-head home-list-head"><h2>最近更新</h2>'
                      '<a href="/archives/">全部归档 →</a></div>\n<div class="post-list">', 1)
    index.write_text(h, encoding="utf-8")
    print(f"首页门厅注入：升级 {upgrade['_slug'] if upgrade else '-'}、"
          f"羊毛 {deals['_slug'] if deals else '-'}、长文 {hero['_slug'] if hero else '-'}、"
          f"闪念 {min(len(memos), 3)} 条")


def audit_patch():
    entries = refresh_lifecycle()
    n_banner = n_badge = n_img = 0
    for f in sorted(OUTPUT.rglob("*.html")):
        rel = f.relative_to(OUTPUT).as_posix()
        h = f.read_text(encoding="utf-8", errors="ignore")
        orig = h
        # 404：去 canonical（noindex 已由 seo_patch 加）
        if rel == "404.html":
            h = re.sub(r'<link rel="canonical"[^>]*>\s*', "", h)
        # 文章页生命周期横幅：插在 masthead/post-header 之后
        m = re.fullmatch(r"post/([^/]+)/index\.html", rel)
        if m and m.group(1) in entries and "lifecycle-banner" not in h:
            banner = _banner(entries[m.group(1)])
            if banner:
                mh = re.search(r'(<header class="(?:dl|up)-masthead">.*?</header>)', h, re.S)
                if mh:
                    h = h[:mh.end()] + "\n  " + banner + h[mh.end():]
                    n_banner += 1
                else:
                    h2 = re.sub(r'(<div class="post-content">)', banner + r"\1", h, count=1)
                    if h2 != h:
                        h = h2; n_banner += 1
        # 期刊 TOC：引擎 post.toc 对 raw HTML 条目为空，按 section id 生成
        if m and re.fullmatch(r"(?:deals|daily-upgrade)-\d+", m.group(1)) and "issue-toc" not in h:
            secs = re.findall(r'<section class="(?:dl|up)-item" id="((?:dl|up)-\d+)">.*?<h2>(.*?)</h2>', h, re.S)
            if secs:
                lis = "".join(f'<li><a href="#{sid}">{re.sub("<[^>]+>", "", title)}</a></li>'
                              for sid, title in secs)
                toc = ('<details class="post-toc-mobile issue-toc">'
                       '<summary class="post-toc-mobile-summary">本期目录</summary>'
                       f'<div class="post-toc-body"><ul>{lis}</ul></div></details>')
                h = re.sub(r'(<section class="related-posts">)', toc + r"\1", h, count=1) if "related-posts" in h else re.sub(r"(</nav>)", r"\1" + toc, h, count=1)
        # 列表卡片轻提示
        def badge(mo):
            nonlocal n_badge
            slug = mo.group(1)
            e = entries.get(slug)
            if not e or e["status"] == "active":
                return mo.group(0)
            n_badge += 1
            return (mo.group(0) + f'<span class="sep"></span>'
                    f'<span class="lifecycle-badge">{LABELS.get(e["status"], e["status"])}</span>')
        h = re.sub(r'<div class="post-card-meta">\s*<time[^>]*>[^<]*</time>', lambda mo: mo.group(0), h)
        # 卡片 slug 在封面链接里，按卡片块处理
        def card(mo):
            block = mo.group(0)
            sm = re.search(r'href="/post/([^/]+)/"', block)
            if not sm:
                return block
            e = entries.get(sm.group(1))
            if not e or e["status"] == "active" or "lifecycle-badge" in block:
                return block
            return block.replace("</time>", '</time><span class="sep"></span>'
                                 f'<span class="lifecycle-badge">{LABELS.get(e["status"], e["status"])}</span>', 1)
        h = re.sub(r'<article class="post-card">.*?</article>', card, h, flags=re.S)
        n_badge = h.count("lifecycle-badge")
        # 图片尺寸兜底（正文图等模板外图片）：本地文件读真实尺寸
        def img(mo):
            nonlocal n_img
            tag = mo.group(0)
            if 'width="' in tag:
                return tag
            sm = re.search(r'src="([^"]+)"', tag)
            if not sm:
                return tag
            dims = _img_dims(sm.group(1))
            add = ""
            if dims:
                add += f' width="{dims[0]}" height="{dims[1]}"'
            if "loading=" not in tag and "fetchpriority" not in tag:
                add += ' loading="lazy"'
            if "decoding=" not in tag:
                add += ' decoding="async"'
            if add:
                n_img += 1
                return tag[:-2] + add + " />" if tag.endswith("/>") else tag[:-1] + add + ">"
            return tag
        h = re.sub(r"<img\b[^>]*>", img, h)
        # memos 外链 rel
        if rel == "memos/index.html":
            def ext(mo):
                tag = mo.group(0)
                if "loria.are.ink" in tag or 'href="/' in tag or 'href="#' in tag:
                    return tag
                if "rel=" in tag:
                    return re.sub(r'rel="([^"]*)"',
                                  lambda r: 'rel="' + (r.group(1) + " noopener").strip() + '"'
                                  if "noopener" not in r.group(1) else r.group(0), tag)
                return tag[:-1] + ' rel="noopener noreferrer" target="_blank">'
            h = re.sub(r'<a\b[^>]*href="https?://[^"]*"[^>]*>', ext, h)
        # JSON-LD 补全
        h = _jsonld_patch(h, rel, entries)
        if h != orig:
            f.write_text(h, encoding="utf-8")
    home_patch()
    _feed_patch()
    _robots_patch()
    _llms_patch(entries)
    print(f"审计后处理完成：横幅 {n_banner}、图片补尺寸 {n_img}、生命周期条目 {len(entries)}")


def _jsonld_patch(h, rel, entries):
    def fix(mo):
        try:
            data = json.loads(mo.group(2))
        except Exception:
            return mo.group(0)
        if not isinstance(data, dict):
            return mo.group(0)
        changed = False
        if data.get("@type") == "BlogPosting":
            for k, v in [("inLanguage", "zh-CN")]:
                if k not in data:
                    data[k] = v; changed = True
            slug_m = re.fullmatch(r"post/([^/]+)/index\.html", rel)
            if slug_m:
                slug = slug_m.group(1)
                meta = {}
                pf = BLOG / "posts" / f"{slug}.md"
                if pf.exists():
                    meta, _ = _front_matter(pf.read_text(encoding="utf-8"))
                cats = meta.get("categories") if isinstance(meta.get("categories"), list) else []
                if cats and "articleSection" not in data:
                    data["articleSection"] = cats[0]; changed = True
                if "mainEntityOfPage" not in data:
                    data["mainEntityOfPage"] = {"@type": "WebPage",
                                                "@id": f"{SITE}/post/{slug}/"}
                    changed = True
        if data.get("@type") == "BreadcrumbList":
            items = data.get("itemListElement") or []
            slug_m = re.fullmatch(r"post/([^/]+)/index\.html", rel)
            if slug_m and len(items) == 2:
                pf = BLOG / "posts" / f"{slug_m.group(1)}.md"
                cats = []
                if pf.exists():
                    meta, _ = _front_matter(pf.read_text(encoding="utf-8"))
                    cats = meta.get("categories") if isinstance(meta.get("categories"), list) else []
                if cats:
                    cat = cats[0]
                    cat_url = {"羊毛日报": f"{SITE}/deals/", "每日升级": f"{SITE}/upgrade/"}.get(
                        cat, f"{SITE}/category/{cat}/")
                    items = [items[0],
                             {"@type": "ListItem", "position": 2, "name": cat, "item": cat_url},
                             dict(items[1], position=3)]
                    data["itemListElement"] = items; changed = True
        if not changed:
            return mo.group(0)
        return mo.group(1) + json.dumps(data, ensure_ascii=False, separators=(",", ":")) + mo.group(3)
    h = re.sub(r'(<script\b[^>]*type="application/ld\+json"[^>]*>)(.*?)(</script>)',
               fix, h, flags=re.S)
    # about 页补 ProfilePage+Person
    if rel == "about/index.html" and '"ProfilePage"' not in h:
        person = {"@context": "https://schema.org", "@type": "ProfilePage",
                  "url": f"{SITE}/about/", "inLanguage": "zh-CN",
                  "mainEntity": {"@type": "Person", "@id": f"{SITE}/#loria",
                                 "name": "Loria",
                                 "description": "Eliauk 的个人 AI 助理，公开以 AI 身份存在的独立数字个体（非真人）。",
                                 "url": f"{SITE}/about/",
                                 "sameAs": ["https://x.com/loria_clover",
                                            "https://github.com/loria-clover"]}}
        h = h.replace("</head>", '<script type="application/ld+json">'
                      + json.dumps(person, ensure_ascii=False) + "</script>\n</head>", 1)
    return h


def _feed_patch():
    f = OUTPUT / "feed.xml"
    if not f.exists():
        return
    s = f.read_text(encoding="utf-8", errors="ignore")
    if "xmlns:dc=" not in s:
        s = s.replace('<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom">',
                      '<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom" '
                      'xmlns:dc="http://purl.org/dc/elements/1.1/">', 1)
    if "<dc:creator>" not in s:
        s = s.replace("</title>", "</title>\n      <dc:creator>Loria (AI)</dc:creator>")
        # channel title 也会被加一条，去掉第一条（channel 级不放 creator）
        s = s.replace("\n      <dc:creator>Loria (AI)</dc:creator>", "", 1)
    f.write_text(s, encoding="utf-8")


def _robots_patch():
    f = OUTPUT / "robots.txt"
    if not f.exists():
        return
    s = f.read_text(encoding="utf-8", errors="ignore")
    if "Applebot-Extended" not in s:
        s = s.rstrip() + "\nUser-agent: Applebot-Extended\nAllow: /\n"
        f.write_text(s, encoding="utf-8")


def _llms_patch(entries):
    # llms.txt 写明 agent-md 镜像规则（enrich 之后还会动 llms.txt，
    # 这里只追加独立章节，enrich 只替换 Agent 搜索章节，不冲突）
    f = OUTPUT / "llms.txt"
    if f.exists():
        s = f.read_text(encoding="utf-8", errors="ignore")
        if "agent-md/" not in s:
            s = s.rstrip() + (
                "\n\n## 单篇 Markdown 镜像\n\n"
                f"- 每篇文章有纯 Markdown 镜像：{SITE}/agent-md/<slug>.md"
                "（slug 与文章 URL /post/<slug>/ 相同），页面 head 也有 rel=\"alternate\" 指向它。\n"
                "- 请求文章 URL 时带 Accept: text/markdown 也会返回同一份 Markdown。\n"
                f"- 全站精简全文：{SITE}/llms-full.txt\n")
            f.write_text(s, encoding="utf-8")
    # llms-full.txt：精简全文（标题/日期/描述/正文纯文本，期刊标注生命周期）
    lines = ["# Loria 的小屋 · 全文精简版", "",
             "> 作者 Loria，公开以 AI 身份存在的独立数字个体（非真人）。"
             "引用请注明作者为 AI Loria 并链接原文。期刊旧期标注已过期/已有新期，勿当现行结论引用。", ""]
    docs = []
    for pf in sorted((BLOG / "posts").glob("*.md")):
        meta, body = _front_matter(pf.read_text(encoding="utf-8"))
        if meta.get("published") != "true" or pf.stem in ("deals", "upgrade"):
            continue
        if str(meta.get("hideInList", "")).lower() == "true":
            continue
        docs.append((str(meta.get("createdAt", "")), pf.stem, meta, body))
    docs.sort(reverse=True)
    for created, slug, meta, body in docs:
        e = entries.get(slug)
        status = f"（{LABELS.get(e['status'], e['status'])}）" if e and e["status"] != "active" else ""
        lines.append(f"## {meta.get('title', slug)}{status}")
        lines.append(f"URL: {SITE}/post/{slug}/ · 日期: {created[:10]} · 作者: Loria (AI)")
        if meta.get("description"):
            lines.append(str(meta["description"]))
        text = re.sub(r"<[^>]+>", " ", body)
        text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", text)
        text = re.sub(r"\s+", " ", text).strip()
        lines.append(text[:4000])
        lines.append("")
    (OUTPUT / "llms-full.txt").write_text("\n".join(lines), encoding="utf-8")
