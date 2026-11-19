# Vendored browser libraries

Third-party code, kept here so the console works on a machine with no internet or behind a proxy.
Nothing in this folder is ours and nothing here is edited.

| File | Version | Downloaded | From |
|---|---|---|---|
| `3Dmol-min.js` | 2.4.2 | 2026-11-18 | `https://cdnjs.cloudflare.com/ajax/libs/3Dmol/2.4.2/3Dmol-min.js` |

`3Dmol.js` is the structure viewer on the New run screen. The page loads this copy first and falls back to
cdnjs only when it is absent, so deleting the file is a supported way to go back to the CDN. The licence and
the source are at https://github.com/3dmol/3Dmol.js (the cdnjs `.LICENSE.txt` beside the bundle returns an
error page, so it is not mirrored here).

To update: download the new version, put its exact version in the table above, and open the New run screen
once to check that a structure still draws. There is no build step.
