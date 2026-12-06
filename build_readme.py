import json
import re
import pathlib
import ssl
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime

BASE = "https://krisyotam.com"
ESSAYS_URL = f"{BASE}/api/content?type=essays"
BLOG_URL = f"{BASE}/api/content?type=blog"
TIL_URL = f"{BASE}/api/content?type=til"


def feed_tls_context():
    context = ssl.create_default_context()
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    context.set_alpn_protocols(["http/1.1"])
    # Python 3.15+ and an OpenSSL build with this hybrid group are required.
    # https://docs.python.org/3.15/library/ssl.html#ssl.SSLContext.set_groups
    if not hasattr(context, "set_groups"):
        raise RuntimeError("Feed HTTPS requires Python 3.15+ with SSLContext.set_groups")
    try:
        context.set_groups("X25519MLKEM768")
    except (ssl.SSLError, ValueError, NotImplementedError) as exc:
        raise RuntimeError("Feed HTTPS requires OpenSSL support for X25519MLKEM768") from exc
    return context


class HTTPSOnlyRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urllib.parse.urlsplit(newurl).scheme.lower() != "https":
            raise urllib.error.URLError("Feed redirects must retain HTTPS")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch_json(url):
    if urllib.parse.urlsplit(url).scheme.lower() != "https":
        raise ValueError("Feed URLs must use HTTPS")
    opener = urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=feed_tls_context()),
        HTTPSOnlyRedirectHandler(),
    )
    req = urllib.request.Request(url)
    # Propagate fetch failures so main never replaces feed sections with empty data.
    with opener.open(req) as resp:
        data = json.loads(resp.read().decode())
    # essays endpoint wraps in {"essays": [...]}
    if isinstance(data, dict) and "essays" in data:
        return data["essays"]
    return data


def fmt_entry(title, url, date_str):
    if date_str:
        return f"* [{title}]({url}) - {date_str}"
    return f"* [{title}]({url})"


def build_essays(items, limit=8):
    lines = ["### On the Essays"]
    sorted_items = sorted(items, key=lambda x: x.get("start_date") or "", reverse=True)
    for item in sorted_items[:limit]:
        cat = (item.get("category") or "unknown").lower().replace(" ", "-")
        slug = item["slug"]
        url = f"{BASE}/essays/{cat}/{slug}"
        lines.append(fmt_entry(item["title"], url, item.get("start_date")))
    if not items:
        lines.append("*Nothing yet.*")
    lines.append("")
    lines.append(f"More on [krisyotam.com/essays]({BASE}/essays)")
    return "\n".join(lines)


def build_blog(items, limit=8):
    lines = ["### On my Blog"]
    sorted_items = sorted(items, key=lambda x: x.get("start_date") or "", reverse=True)
    for item in sorted_items[:limit]:
        cat = (item.get("category") or "unknown").lower().replace(" ", "-")
        slug = item["slug"]
        url = f"{BASE}/blog/{cat}/{slug}"
        lines.append(fmt_entry(item["title"], url, item.get("start_date")))
    if not items:
        lines.append("*Nothing yet.*")
    lines.append("")
    lines.append(f"More on [krisyotam.com/blog]({BASE}/blog)")
    return "\n".join(lines)


def build_til(items, limit=8):
    lines = ["### TIL"]
    sorted_items = sorted(items, key=lambda x: x.get("date") or "", reverse=True)
    for item in sorted_items[:limit]:
        slug = item["slug"]
        url = f"{BASE}/til/{slug}"
        lines.append(fmt_entry(item["title"], url, item.get("date")))
    if not items:
        lines.append("*Nothing yet.*")
    lines.append("")
    lines.append(f"More on [krisyotam.com/til]({BASE}/til)")
    return "\n".join(lines)


def replace_section(content, marker, replacement):
    pattern = re.compile(
        rf"(<!-- {marker} starts -->).*?(<!-- {marker} ends -->)",
        re.DOTALL,
    )
    return pattern.sub(rf"\1\n{replacement}\n\2", content)


def main():
    essays = fetch_json(ESSAYS_URL)
    blog = fetch_json(BLOG_URL)
    til = fetch_json(TIL_URL)

    readme = pathlib.Path("README.md").read_text()

    readme = replace_section(readme, "essays", build_essays(essays))
    readme = replace_section(readme, "blog", build_blog(blog))
    readme = replace_section(readme, "til", build_til(til))

    pathlib.Path("README.md").write_text(readme)
    print(f"README updated: {len(essays)} essays, {len(blog)} blog, {len(til)} TILs")


if __name__ == "__main__":
    main()
