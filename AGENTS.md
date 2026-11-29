# gregyuzik

Greg's GitHub profile: GitHub shows this public repo's `README.md` on the profile page, github.com/gregyuzik. Nothing builds or deploys: a merge to `main` is on the profile at once. The app lines follow each app's current App Store listing (#13).

- Every tracked file is public, so `ALLOWED` in `scripts/check-profile.py` lists every file the repo may hold: a new one goes there first, with a check for its type.
- The gate, `scripts/git-hooks/pre-push`, runs whole on every push, plain or full, in about a second: shellcheck, then `scripts/check-profile.py` over HEAD's tree (the tracked files, README.md there, links and images that resolve and are https, no raw HTML GitHub strips, nothing private). The hook's header and the script's docstring have the detail.
