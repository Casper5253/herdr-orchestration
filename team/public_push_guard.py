"""git pre-push guard for every repository on a machine. Install once:

  git config --global hook.public-guard.event pre-push
  git config --global hook.public-guard.command "python -I <path>/public_push_guard.py"

A push to a PUBLIC GitHub repository may only update its default branch, and none of the new commits
may contain a private working folder. A host or repository that cannot be checked counts as public.
Private repositories and local folders are not limited.
"""
import json, re, subprocess, sys

PRIVATE = re.compile(r'(^|/)(\.artifacts|\.hx|\.tmp|\.spars|cloud-briefs)(/|$)|(^|/)\.env(\.(?!example$)[^/]*)?$')


def run(*a):
    return subprocess.run(a, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=40)


def target(url):
    """(kind, default branch): 'local', 'private', 'public' or 'unknown'."""
    if not re.match(r'^(https?|ssh|git)://|^[^/\\]+@[^/\\]+:', url):
        return 'local', None
    m = re.search(r'github\.com[:/]+([^/]+)/([^/]+?)(\.git)?/?$', url)
    if not m:
        return 'unknown', None
    try:
        r = run('gh', 'api', f'repos/{m[1]}/{m[2]}')
        d = json.loads(r.stdout)
        return ('private' if d['private'] is True else 'public'), d['default_branch']
    except Exception:
        return 'unknown', None


def problems(lines, kind, default):
    out = []
    for line in lines:
        _, sha, ref, old = line.split()
        if not sha.strip('0'):
            continue  # deleting a branch uploads nothing
        if ref != f'refs/heads/{default}':
            out.append(f'{ref} is not the main branch, and everything there is visible to anyone')
            continue
        span = [sha] if not old.strip('0') or run('git', 'cat-file', '-e', old).returncode else [f'{old}..{sha}']
        r = run('git', 'log', '--format=', '--name-only', '--diff-filter=d', '-m', '-z', *span)
        if r.returncode:
            out.append(f'{ref}: the new commits could not be read')
            continue
        bad = sorted({p for p in r.stdout.replace('\n', '\0').split('\0') if p and PRIVATE.search(p)})
        if bad:
            out.append(f'{ref} holds {len(bad)} private working file(s), for example {bad[0]}')
    return out


def main():
    url = sys.argv[2] if len(sys.argv) > 2 else ''
    lines = [l for l in sys.stdin.read().splitlines() if l.strip()]
    kind, default = target(url)
    if kind in ('local', 'private') or not lines:
        return 0
    if kind == 'unknown':
        print(f'push refused: cannot tell whether this repository is public ({re.sub(r"//[^@/]*@", "//", url)}).\n'
              'Check that gh is signed in and online, then push again.', file=sys.stderr)
        return 1
    bad = problems(lines, kind, default)
    for b in bad:
        print(f'push refused, this repository is PUBLIC: {b}.', file=sys.stderr)
    if bad:
        print('Task branches and cloud briefs belong in the private repository of the project.', file=sys.stderr)
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main())
