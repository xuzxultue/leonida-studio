# Releasing a new version

1. Raise `VERSION` in `app/server.py` (for example `1.0.1`).
2. Build the installer:

   ```powershell
   app\venv\Scripts\python.exe tools\build_release.py
   ```

   It prints the installer's path and SHA-256: `dist\Leonida Studio Setup 1.0.1.exe`.
3. Commit, tag and push:

   ```powershell
   git commit -am "Leonida Studio 1.0.1"
   git tag v1.0.1
   git push --follow-tags
   ```
4. On GitHub: **Releases → Draft a new release**, pick the tag `v1.0.1`, write what's new (people see it under
   "What's new" in the app), attach `Leonida Studio Setup 1.0.1.exe`, and publish.

Installed copies see the new release the next time they start. The asset's name must start with
`Leonida Studio Setup` and end with `.exe`. GitHub's SHA-256 for the asset is what the app checks the
download against.

The repository the app asks is set in `app/update.json` (`{"repo": "owner/name"}`); with an empty name the
app does not check for updates.
