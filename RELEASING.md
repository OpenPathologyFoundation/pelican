# Releasing Pelican

Pelican has one version for the whole repository: the tile server and the
viewer are released together, as `MAJOR.MINOR.PATCH`.

## Where the version is

| What | Where its version comes from |
|------|------------------------------|
| A release | The git tag `vMAJOR.MINOR.PATCH` on a commit of `main` |
| Tile server and the other Python packages | The most recent tag, read from git when the package is installed. `/health` and `/docs` report it. On the tagged commit it is `0.1.0`; three commits later it is `0.1.1.dev3+g<commit>`. |
| Viewer and its packages | The `version` field of `digital-viewer/package.json` and of every `digital-viewer/packages/*/package.json`. They are always the same; CI fails when they are not. |
| Tile server Docker image | `--build-arg VERSION=...` when it is built: there is no git history inside the build. |

## What starts what

| Event | What runs | Workflow |
|-------|-----------|----------|
| A pull request | Viewer on Node 24 and 26, tile server on Python 3.12 and 3.15 | `ci.yml` |
| A pull request that changes dependencies; every Monday | `npm audit` and `pip-audit` | `audit.yml` |
| A tag `vMAJOR.MINOR.PATCH` is pushed | The checks below, then a GitHub Release | `release.yml` |

A tag of any other shape (`v0.2`, `v0.2.0-rc1`, `test`) starts nothing.

When a release tag is pushed, `release.yml`:

1. checks that the tag is the version the viewer declares, and that the
   tagged commit is on `main`;
2. runs everything `ci.yml` runs, on the tagged commit;
3. only if both passed, publishes a GitHub Release named after the tag, with
   notes made from the pull requests merged since the previous release.

If a step fails there is no release. Fix the cause on `main`, then tag again
(see "A release that failed").

## Make a release

1. Set the new version in the viewer, on a branch, and merge it to `main`
   through a pull request:

   ```bash
   cd digital-viewer
   npm version 0.2.0 --workspaces --include-workspace-root --no-git-tag-version
   node scripts/check-versions.mjs
   ```

2. Tag the merged commit and push the tag:

   ```bash
   git switch main && git pull
   git tag -a v0.2.0 -m "Pelican 0.2.0"
   git push origin v0.2.0
   ```

3. Watch it: `gh run watch` or the repository's Actions page. The release
   appears under Releases when the run is green.

Which number to raise: PATCH for fixes, MINOR for new features, MAJOR for a
change that breaks an existing deployment (an API route, a setting, the
database it expects). While the version is below 1.0, a breaking change
raises MINOR.

## A release that failed

The tag exists but there is no release. Delete the tag, fix `main`, and tag
the fixed commit:

```bash
git push origin --delete v0.2.0
git tag -d v0.2.0
```

Do this only for a tag that never became a release. A published release is
not replaced: release the fix as the next PATCH version.
