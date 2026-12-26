"""Release gate for the SOURCE-ONLY snapshot (not a general secret detector).

Default: scan tracked plus nonignored to-be-tracked working files, without reading
ignored runtime state. --ref HEAD audits exact Git blobs, including file modes.
Use --denylist with one identifying literal per line in a LOCAL file outside
this repository. Never publish the denylist, its values, matches, or digests.
No network or subprocess other than read-only Git. No dependency installation.
"""
from __future__ import annotations

import argparse
from collections import Counter
import ipaddress
import posixpath
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
from urllib.parse import unquote, urlsplit


TOP = frozenset(("android", "client", "deploy", "docs", "examples", "liora", "scripts",
                 "server", "tests", ".github"))
ROOT = frozenset((".gitattributes", ".gitignore", ".dockerignore", ".env.example", "README.md",
                  "SECURITY.md", "THIRD_PARTY.md", "CHANGELOG.md", "requirements-word.txt",
                  "compose.yaml", "compose.yml", "docker-compose.yml", "docker-compose.yaml",
                  "pytest.ini", "pyproject.toml", "Dockerfile", "NOTICE.md"))
SUFFIX = frozenset((".bash", ".bat", ".cfg", ".cmd", ".conf", ".css", ".cjs", ".dist",
                    ".env.example", ".example", ".gradle", ".html", ".ini", ".js", ".json",
                    ".kt", ".kts", ".md", ".mjs", ".pro", ".properties", ".ps1", ".py",
                    ".sh", ".svg", ".toml", ".ts", ".txt", ".webmanifest", ".xml", ".yaml",
                    ".yml"))
BASENAMES = frozenset(("Dockerfile", "gradlew", ".dockerignore", ".gitignore", ".gitattributes"))
RUNTIME_DIRS = frozenset((".git", ".gradle", ".idea", ".venv", "venv", "__pycache__",
                         ".pytest_cache", "build", "output", "releases", "node_modules",
                         "private", "secrets", "uploads", "thumbnails", "vendor", "third-party", "third_party", ".mypy_cache", ".test-data"))
SENSITIVE_FILES = frozenset(("local.properties", "keystore.properties", ".env", ".admin_bootstrap",
                            ".jwt_secret", "update.json", "credentials.json", "cookie.json",
                            "cookies.json", "cookies.txt", "id_rsa", "id_ed25519"))
SENSITIVE_EXTENSIONS = (".zip", ".apk", ".aab", ".jar", ".exe", ".dll", ".so", ".bin", ".p12",
                        ".pfx", ".pem", ".key", ".jks", ".keystore", ".db", ".sqlite",
                        ".sqlite3", ".sqlite-wal", ".sqlite-shm", ".docx", ".xlsx", ".pdf",
                        ".mp4", ".mp3", ".wav", ".ogg", ".webp", ".png", ".jpg", ".pyc", ".log")
PRIVATE_MODULES = frozenset(("jssignatureengine.kt", "risksignaturedanmakusource.kt", "pushframecodec.kt"))
ENV_SECRET = re.compile(r"^(?:export\s+)?(?P<key>[A-Za-z][A-Za-z0-9_]*)\s*=\s*(?P<value>.*)$")
SECRET_KEY = re.compile(r"(?:^|_)(?:api_key|access_token|client_secret|jwt_secret|admin_password|password|passphrase|signing_key|webhook_secret|private_key|subscription_key)$", re.I)
V6_URL = re.compile(r"(?:https?|wss?)://\[([0-9A-Fa-f:]{2,})(?:%[\w-]+)?\]", re.I)
TEXT_RULES = {
    "private-key-block": re.compile(r"-----BEGIN (?:[A-Z0-9 ]* )?PRIVATE KEY-----"),
    "credential-shape": re.compile(r"(?<![A-Za-z0-9])(?:gh[pousr]_[A-Za-z0-9_]{30,}|github_pat_[A-Za-z0-9_]{30,}|"
                                   r"AKIA[A-Z0-9]{16}|AIza[0-9A-Za-z_\-]{35}|"
                                   r"sk-(?:proj-|svcacct-)?[A-Za-z0-9_\-]{22,})"),
    "jwt-literal": re.compile(r"(?<![\w-])eyJ[A-Za-z0-9_\-]{12,}\.eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}"),
    "credential-url": re.compile(r"(?:https?|wss?|postgres(?:ql)?|mysql|redis)://[^/\s<>:@]+:[^/\s<>@]+@"),
    "private-path": re.compile(r"[A-Za-z]:[\\/](?:Users|Documents and Settings)[\\/]|/home/(?:ubuntu|ec2-user|admin)/", re.I),
    "likely-personal-mail": re.compile(r"\b[A-Za-z0-9_.+%-]+@(?:qq|gmail|163|126|outlook|hotmail)\.com\b", re.I),
    "cn-mobile-literal": re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"),
    "binary-payload": re.compile(r"(?:data:(?!image/svg\+xml)[\w.+/-]+;base64,)[A-Za-z0-9+/=]{160,}",re.I),
    "private-implementation": re.compile(r"\b(?:JsSignatureEngine|RiskSignatureDanmakuSource|PushFrameCodec)\b"),
    "wordpress-ooxml-archive": re.compile(r"UEsDB[A-Za-z0-9+/=]{128,}"),
}
ASSIGN = re.compile(r"""(?i)(?<![-\w])(?:[a-z0-9_]*(?:api_?key|access_?token|client_?secret|signing_?key|storePassword|keyPassword)|password)\s*["']?\s*[:=]\s*["']([A-Za-z0-9/_+=-]{12,})["']""")
IP = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")
DOC_ADDR = [ipaddress.ip_network(n) for n in (
    "127.0.0.0/8", "192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24",
    "10.0.2.2/32", "0.0.0.0/32", "255.255.255.255/32")]
URL = re.compile(r"""(?:https?|wss?)://(?:[a-z\d.-]+\.)+[a-z]{2,}(?=[\s:/?#'"<>)\]]|$)""", re.I)
ROOM_NUMBER = re.compile(r"""(?i)(?:live\.douyin\.com/|(?:web_?rid|room_?id|reflow\s+id)\s*["']?\s*[:=]\s*["']?)\s*(\d{10,22})(?!\d)""")
CORE_DOMAINS = frozenset(("www.w3.org","schemas.android.com","schemas.openxmlformats.org",
    "schema.org","schemas.microsoft.com","purl.oclc.org","www.ecma-international.org",
    "live.douyin.com","v.douyin.com","vdouyin.com","www.douyin.com","help.aliyun.com",
    "dashscope.aliyuncs.com","dashscope-intl.aliyuncs.com","api.minimax.chat","api.minimaxi.com",
    "api.minimax.io","api.openai.com","api.deepseek.com"))
SAMPLE_SUFFIX = (".invalid",".localhost",".test",".example",".example.org",".example.com",".example.net")
DOCS_HOSTS = frozenset(("github.com","www.python.org","docs.python.org","pypi.org","python-docx.readthedocs.io",
    "developer.android.com","developer.android.google.cn","android.googlesource.com","kotlinlang.org",
    "gradle.org","docs.gradle.org","services.gradle.org","plugins.gradle.org","junit.org","ffmpeg.org",
    "dagger.dev","square.github.io","fastapi.tiangolo.com","www.uvicorn.org","www.python-httpx.org",
    "sqlmodel.tiangolo.com","android-developers.googleblog.com","www.sqlite.org","www.jetbrains.com",
    "opensource.org","spdx.org","learn.microsoft.com","docs.docker.com","maven.google.com",
    "api.search.brave.com","api-dashboard.search.brave.com","search.maven.org","central.sonatype.com","www.docker.com","playwright.dev"))
MAX = 4*1024*1024

def path_error(name, mode):
    p = PurePosixPath(name)
    bits = p.parts
    if not bits or any(x in ("", "..", ".") for x in bits) or p.is_absolute() or "\\" in name or any(ord(c)<32 for c in name):
        return "invalid-path"
    if mode and mode not in ("100644", "100755"):
        return "non-regular-file"
    if (len(bits) == 1 and name not in ROOT) or (len(bits) > 1 and bits[0] not in TOP):
        return "non-product-path"
    low = p.name.lower()
    if (low in SENSITIVE_FILES or low.endswith(SENSITIVE_EXTENSIONS) or
            low.startswith(".env") and low != ".env.example" or
            any(x.lower() in RUNTIME_DIRS for x in bits[:-1]) or
            (bits[0].lower() == "server" and len(bits)>1 and bits[1].lower()=="data")):
        return "private-artifact"
    if low in PRIVATE_MODULES: return "excluded-module"
    if p.name not in BASENAMES and p.suffix.lower() not in SUFFIX and name not in ROOT:
        return "non-source-extension"
    return None

def git(root, *args):
    return subprocess.check_output(["git","-C",str(root),*args])

def inventory(root, ref):
    if ref:
        sha=git(root,"rev-parse","--verify","--end-of-options",ref+"^{tree}").decode("ascii").strip()
        for row in git(root,"ls-tree","-rlz",sha).split(b"\0"):
            if not row: continue
            meta, rawpath=row.split(b"\t",1); mode,kind,oid,size=meta.split()
            path=rawpath.decode("utf8", "strict")
            yield path,mode.decode(),(int(size) if kind==b"blob" else 0),lambda oid=oid: git(root,"cat-file","blob",oid.decode())
    else:
        # No walking ignored directories: credentials and production databases are never opened.
        for rawpath in sorted(set(git(root,"ls-files","-coz","--exclude-standard").split(b"\0"))):
            if not rawpath:continue
            path=rawpath.decode("utf8", "strict"); target=root/path
            if not target.exists() and not target.is_symlink():continue
            regular=not target.is_symlink() and target.is_file() and target.resolve().is_relative_to(root)
            yield path,("100644" if regular else "120000"),target.lstat().st_size,lambda t=target: t.read_bytes()

def inspect(path, text, terms):
    flags=set()
    if path == "scripts/public_audit.py":
        # Regex definitions describe example secret shapes and forbidden path names.
        # The auditor itself is still checked for actual secrets, private literals, and URLs.
        allow_schema = ("private-implementation",)
    else: allow_schema=()
    for n,line in enumerate(text.splitlines(),1):
        if path.endswith(".env.example"):
            m=ENV_SECRET.fullmatch(line.strip())
            if m and SECRET_KEY.search(m["key"]):
                sample=m["value"].split("#",1)[0].strip().strip("\"'")
                if sample and not (sample.startswith("${") and sample.endswith("}")):
                    flags.add((n,"filled-secret-in-env-example"))
        for v in V6_URL.findall(line):
            try:
                addr=ipaddress.IPv6Address(v)
            except ValueError:
                continue
            if not addr.is_loopback and addr not in ipaddress.ip_network("2001:db8::/32"):
                flags.add((n,"network-address"))
        for tag, pattern in TEXT_RULES.items():
            if tag in allow_schema:continue
            if pattern.search(line):
                if tag == "credential-url" and ("/src/test/" in path or path.startswith("server/public_tests/")):
                    extras = [u for u in re.findall(r"(?:https?|wss?)://[^\s\"'<>]+", line) if "@" in u.split("/",3)[2]]
                    def fake_url(u):
                        try: ident=urlsplit(u); host=(ident.hostname or "").lower()
                        except ValueError:return False
                        # Only literal sandbox fixtures: no provider tokens or realistic user credentials.
                        sandbox = host in {"example.com","example.org"} or host.endswith(SAMPLE_SUFFIX)
                        short_mock = (ident.username,ident.password)==("u","p")
                        return (sandbox and (ident.username or "") in {"u","user","demo","operator","username"} and (ident.password or "") in {"p","pw","pass","demo","secret","password"}) or (host=="live.douyin.com" and short_mock)
                    if extras and all(fake_url(u) for u in extras):continue
                flags.add((n,tag))
        if any(t in line.casefold() for t in terms): flags.add((n,"private-dictionary-match"))
        if ROOM_NUMBER.search(line):flags.add((n,"room-number"))
        for m in ASSIGN.finditer(line):
            val=m.group(1).lower()
            if not any(x in val for x in ("example","sample","placeholder","fixture","your_", "change-me","changeme","set-me")):
                flags.add((n,"credential-assignment"))
        for m in IP.finditer(line):
            val=m[0]
            try: ip=ipaddress.ip_address(val)
            except ValueError:continue
            # Dependency versions alone are not network destinations.
            as_endpoint = re.search(r"://$|^\s*$|(?:host|server|addr|cidr|ip)\s*[:=]\s*['\"]?$",line[:m.start()],re.I)
            authority = m.end()<len(line) and line[m.end()] in ":/"
            if any(ip in zone for zone in DOC_ADDR) or not (as_endpoint or authority):continue
            # Special networks may be range boundary constants in address-validation code.
            if "/" in line[m.end():m.end()+1] and not as_endpoint:continue
            flags.add((n,"network-address"))
        for value in URL.findall(line):
            host=(urlsplit(value).hostname or "").lower().rstrip(".")
            if (host in CORE_DOMAINS or host in ("example.com","example.org","example.net")
                or host.endswith(SAMPLE_SUFFIX)):continue
            if (path.endswith((".md",".txt",".properties",".kts")) and host in DOCS_HOSTS):continue
            flags.add((n,"external-destination"))
    return flags

LINK = re.compile(r"(?<!!)\[[^\]\n]+\]\(([^ )\n]+)\)")

def markdown_refs(path,text):
    for n,line in enumerate(text.splitlines(),1):
        if line.lstrip().startswith(("\\\x60"*3)):
            yield n,None,"escaped-markdown-fence"
        for match in LINK.finditer(line):
            link=match[1].strip("<>")
            if link.startswith(("#","mailto:")) or urlsplit(link).scheme:continue
            target=unquote(link.split("#",1)[0].split("?",1)[0])
            if not target:continue
            name=posixpath.normpath(posixpath.join(posixpath.dirname(path),target))
            yield n,name,"missing-or-outside-markdown-target"

def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root",type=Path,default=Path(__file__).resolve().parents[1])
    ap.add_argument("--ref",help="git commit/tree to inspect instead of the working files")
    ap.add_argument("--denylist",type=Path,help="private release markers, outside the checkout")
    a=ap.parse_args(); root=a.root.resolve()
    if not (root/".git").exists():ap.error("root must be a Git checkout")
    terms=[]
    if a.denylist:
        f=a.denylist.resolve()
        if f.is_relative_to(root):ap.error("private denylist must be outside the checkout")
        terms=[x.strip().casefold() for x in f.read_text("utf-8-sig").splitlines() if x.strip()]
    checked=0; findings=[]; files=set(); md_targets=[]
    for path,mode,size,load in inventory(root,a.ref):
        checked+=1; files.add(path)
        p_error=path_error(path,mode)
        if p_error:
            findings.append((path,0,p_error));continue
        if size>MAX:
            findings.append((path,0,"over-source-size-limit"));continue
        data=load()
        if b"\0" in data:
            findings.append((path,0,"binary-content"));continue
        try:text=data.decode("utf-8-sig")
        except UnicodeDecodeError:
            findings.append((path,0,"not-utf8-source"));continue
        findings.extend((path,n,why) for n,why in inspect(path,text,terms))
        if path.endswith(".md"):
            md_targets.extend((path,n,target,why) for n,target,why in markdown_refs(path,text))
    dirs={str(p) for name in files for p in PurePosixPath(name).parents}
    findings.extend((p,n,why) for p,n,target,why in md_targets if target is None or target not in files|dirs)
    for path,n,reason in sorted(findings):
        clean="".join(c if c.isprintable() else "?" for c in path)
        print(f"{clean}:{n}: {reason}")
    counts=Counter(x[2] for x in findings)
    print(f"Scanned {checked} source paths; {len(findings)} findings; local denylist "
          f"{'enabled' if terms else 'not supplied'}.")
    if counts:print("; ".join(f"{k}={v}" for k,v in sorted(counts.items())))
    return int(bool(findings))  # this gate does not certify rights, provenance, or absence of secrets

if __name__=="__main__":
    raise SystemExit(main())
