# Release checklist

1. Ensure `main` is green in GitHub Actions and review the changes since the
   previous release.
2. Update user-facing documentation and the version in `backend/pyproject.toml`
   and `frontend/package.json` when appropriate.
3. Create an annotated semantic-version tag and push it:

   ```sh
   git tag -a v0.1.0 -m "v0.1.0"
   git push origin v0.1.0
   ```

4. The `Release` workflow reruns the release checks and creates a GitHub
   Release with generated notes. Review and edit those notes if needed.

Never put credentials, sessions, proxy URLs with credentials, or database
files in a release artifact.
