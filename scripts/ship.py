"""Inspect a local repository and read remote collaboration records; no mutations."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import shutil
import subprocess

COMMANDS = {"git":None,"gh":["auth","status"],"glab":["auth","status"],
            "vercel":["whoami"],"wrangler":["whoami"],"netlify":["status"],"docker":["info"]}
DEPLOY = ("vercel.json","wrangler.toml","wrangler.jsonc","netlify.toml","render.yaml","Dockerfile","docker-compose.yml","compose.yml")


def command(name, args, root, timeout=8):
    executable=shutil.which(name)
    if not executable:
        return None
    try:
        return subprocess.run([executable,*args],cwd=root,capture_output=True,encoding="utf-8",
                              errors="replace",timeout=timeout,env=os.environ | {"GIT_OPTIONAL_LOCKS":"0",
                              "GIT_TERMINAL_PROMPT":"0","GH_PROMPT_DISABLED":"1"})
    except (OSError,subprocess.TimeoutExpired):
        return None


def doctor(root):
    def probe(item):
        name,args=item
        path=shutil.which(name)
        result=command(name,args,root) if path and args else None
        return name,{"available":bool(path),"status":("ok" if result and result.returncode==0 else
                     "unverified" if path and args else "not applicable")}
    with ThreadPoolExecutor(max_workers=len(COMMANDS)) as executor:
        return dict(executor.map(probe,COMMANDS.items()))


def git(root,*args):
    result=command("git",args,root)
    if result is None or result.returncode:
        raise RuntimeError("Git inspection failed.")
    return result.stdout


def credential_template(content):
    if re.search(r"-----BEGIN [A-Z ]*PRIVATE KEY-----|gh[pousr]_[A-Za-z0-9]{20,}|glpat-[A-Za-z0-9_-]{15,}|AKIA[A-Z0-9]{16}|sk-[A-Za-z0-9_-]{20,}",content):
        return True
    for line in content.splitlines():
        match=re.match(r"\s*(?:export\s+)?([\w]+)\s*=\s*(.*)",line)
        if not match or not re.search(r"password|secret|token|api_?key|private_?key",match[1],re.I):continue
        value=match[2].strip().strip("'\"")
        if (len(value)>=16 and not re.search(r"placeholder|example|change.?me|your[_ -]|dummy|sample|template|replace|\$\{|<|>",value,re.I)
                and len(set(value))>=8 and re.search(r"[A-Za-z]",value) and re.search(r"[0-9]",value)):
            return True
    return False


def inspect(root):
    root=Path(git(root,"rev-parse","--show-toplevel").strip())
    paths=set(git(root,"diff","--name-only","-z").split("\0")) | set(git(root,"diff","--cached","--name-only","-z").split("\0")) | set(git(root,"ls-files","--others","--exclude-standard","-z").split("\0"))
    upstream=command("git",["rev-parse","--abbrev-ref","--symbolic-full-name","@{upstream}"],root)
    committed=""
    candidates=[upstream.stdout.strip()] if upstream and upstream.returncode==0 else ["origin/main","main"]
    for base in candidates:
        probe=command("git",["rev-parse","--verify",base],root) if base else None
        if probe and probe.returncode==0:
            paths.update(git(root,"diff","--name-only","-z",base+"..HEAD","--").split("\0"))
            committed=git(root,"diff","--stat",base+"..HEAD","--")
            break
    alerts=[]
    # A first push can include already committed files without any upstream or worktree changes.
    paths.update(git(root,"ls-files","-z").split("\0"))
    for name in sorted(paths-{""}):
        path=root/name
        basename=path.name.casefold()
        template=basename in {".env.example",".env.sample",".env.template"}
        secret_template=False
        if template and path.is_file() and path.stat().st_size<=1024*1024:
            content=path.read_text(encoding="utf-8",errors="replace")
            secret_template=credential_template(content)
        if secret_template or (not template and (basename==".env" or basename.startswith(".env."))) or re.search(r"\.(pem|key|pfx|p12|kdbx)$",basename) or basename in {"id_rsa","id_ed25519","credentials.json"}:
            alerts.append({"path":name,"reason":"potential secret"})
        if path.is_file() and path.stat().st_size>10*1024*1024:
            alerts.append({"path":name,"reason":"large file (>10 MiB)"})
    checks=[]
    pyproject=(root/"pyproject.toml").read_text(encoding="utf-8",errors="replace") if (root/"pyproject.toml").is_file() else ""
    for name, marker in (("pytest","pytest.ini"),("mypy","mypy.ini"),("ruff","ruff.toml"),("black",".black")):
        if name in pyproject or (root/marker).exists() or (name=="pytest" and (root/"tests").is_dir()):
            checks.append(name)
    if (root/"package.json").is_file():
        scripts=json.loads((root/"package.json").read_text(encoding="utf-8-sig")).get("scripts",{})
        checks += ["npm run "+name for name in ("test","build","lint","typecheck") if name in scripts]
    if (root/"tsconfig.json").exists(): checks.append("tsc --noEmit")
    if any((root/name).exists() for name in ("docker-compose.yml","compose.yml")):checks.append("docker compose config")
    ci=[name for name in (".gitlab-ci.yml",".github/workflows") if (root/name).exists()]
    return {"repository":str(root),"branch":git(root,"branch","--show-current").strip(),
            "status":git(root,"status","--short"),"diffStat":git(root,"diff","--stat"),
            "stagedStat":git(root,"diff","--cached","--stat"),"committedStat":committed,"checks":checks,"ci":ci,
            "deployment":[name for name in DEPLOY if (root/name).exists()],
            "alerts":alerts,"blockedForUpload":bool(alerts)}


def main(arguments=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action",choices=["doctor","inspect","audit","read","draft"])
    parser.add_argument("--root",type=Path,default=Path.cwd())
    parser.add_argument("--platform",choices=["gh","glab"])
    parser.add_argument("--kind",choices=["pr","issue","diff"])
    parser.add_argument("--number",type=int)
    args=parser.parse_args(arguments)
    if args.action=="doctor":
        result=doctor(args.root)
    elif args.action in {"inspect","audit","draft"}:
        result=inspect(args.root)
        if args.action=="draft":
            result["draft"]={"title":"Describe the change","body":"Summary\n"+result["diffStat"]+result["stagedStat"]+"\nVerification (run and record results): "+", ".join(result["checks"])}
    else:
        if not args.platform or not args.kind or not args.number or args.number<1:
            parser.error("read requires --platform, --kind and positive --number")
        noun="pr" if args.platform=="gh" else "mr"
        flags=([noun,"diff"] if args.kind=="diff" else
               [noun if args.kind=="pr" else "issue","view"])
        response=command(args.platform,[*flags,str(args.number)],args.root,timeout=30)
        if response is None or response.returncode:
            parser.exit(1,"Remote read unavailable; check authentication and repository.\n")
        print(response.stdout)
        return
    print(json.dumps(result,ensure_ascii=True,indent=2))
    if args.action=="audit" and result["blockedForUpload"]:
        return 2


if __name__=="__main__":
    raise SystemExit(main())
