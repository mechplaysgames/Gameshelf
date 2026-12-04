# Releasing a Gameshelf update

Every installed copy checks this repo when it starts and every 6 hours. It installs any version tag newer than its own, then restarts itself.

1. Bump the version at the top of `gameshelf.py`, for example `VERSION = "1.1.1"`.
2. Commit and push:
   ```bash
   git add -A && git commit -m "Gameshelf 1.1.1: <what changed>" && git push
   ```
3. Tag the release and push the tag. This step is what publishes the update:
   ```bash
   git tag v1.1.1 && git push origin v1.1.1
   ```
4. Optional: on GitHub, go to **Releases → Draft a new release**, pick the tag and write release notes. The updater uses the release if there is one, and otherwise the tag.

Everyone's Gameshelf picks the update up within 6 hours, or the next time they open it. If an update breaks, the previous version is kept in `~/.local/share/gameshelf/app.previous`.
