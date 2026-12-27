# Releasing the integration

Step by step, in this order. The Mira service and the HA app are released from their own repository, with their own
guide: [miraassist/mira-app, docs/releasing.md](https://github.com/miraassist/mira-app/blob/main/docs/releasing.md).
When both are released together, **the service goes first**: start here when its release is published.

**Nothing is published that the maintainer has not seen.** The title and the notes are in
[release-notes.md](release-notes.md), are shown to the maintainer in full, and only their go allows the tag. The
workflow publishes exactly this file and ends before anything is published when it has no title or no notes for the
tag's version.

## What has to be written

Home Assistant shows both in the update dialog of Mira (Settings → Updates), so they are for users. Both are in
`docs/release-notes.md`: the title in the first line, after `# `, the notes below it.

- **Title** `X.Y.Z: <what is new, in a few words>`: the one to three things a user notices most, without the `v`.
  Released together with the service, it is the service's title.
  - Right: `0.58.0: Token usage, UV index and better routine suggestions`
  - Right, for a patch: `0.51.1: Adding Mira works again`
  - Wrong: `v0.57.0`, `0.57.0`, `Mira 0.40.0`
- **Notes** (New, Changes, Fixes): released together with the service, the service's news first, then the
  integration's own. The homepage takes the first bold item under "New". Internal things stay out. A raised
  `MIN_SERVICE` is said first.

## Steps

1. **Version.** A patch for fixes, a minor version for features or changed configuration. On `main`, with everything
   merged that belongs to it, the same number in `custom_components/mira/const.py` (`VERSION`) and
   `custom_components/mira/manifest.json` (`version`). The workflow refuses a tag that does not match both.
2. **Texts.** Write the title and the notes in `docs/release-notes.md`, in place of the last release's.
3. **Show the title and the notes to the maintainer** and wait for the go. What is shown is the output of

   ```sh
   scripts/release-notes.sh X.Y.Z
   ```

   in full, not a summary: it is exactly what will be published. A go for something else (a merge, the release as
   such) is not a go for the texts. Changed afterwards, they are shown again.
4. **Check and commit.** Commit, then `scripts/check.sh`. It has to pass.
5. **Tag.** At once after the check. This workflow publishes at once, without a draft.

   ```sh
   V=X.Y.Z
   git tag "v$V"
   git push origin main "v$V"
   gh run list -R miraassist/mira --workflow release.yml --limit 1
   gh run watch <id> -R miraassist/mira --exit-status
   ```

   `gh` needs an account that may write to miraassist.
6. **Look at the result.** The title and the notes are the ones from step 3, and `mira.zip` is attached:

   ```sh
   gh release view "v$V" -R miraassist/mira --json name,assets,body
   ```

## When something fails

- **The workflow is red:** find the cause (`gh run view <id> -R miraassist/mira --log-failed`), fix it, set the tag
  anew on the fixed commit (`git tag -f "v$V"`, `git push -f origin "v$V"`) and go on from there.
- **"no title for X.Y.Z" or "no notes":** `docs/release-notes.md` is still the last release's or incomplete. Back to
  step 2; the maintainer sees the texts before the tag is set anew.
- **A published text is wrong:** show the maintainer the corrected one first, then
  `gh release edit "v$V" -R miraassist/mira --title "…" --notes-file <file>`, and correct `docs/release-notes.md`.
- **A user sees no notes in the update dialog** although the release has them: the Marketplace shows none while
  Home Assistant still waits for the restart after the last update of the integration. After the restart they
  should be there.
