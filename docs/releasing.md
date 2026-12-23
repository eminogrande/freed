# Releasing Freehand

## Required checks

The tag-triggered PyPI release calls [the shared CI workflow](../.github/workflows/ci.yml) from the selected release
commit. The publishing job uses `needs: checks`, so a failed or cancelled check prevents publication. It does not
reuse a green result from a different commit on `main`.

The shared checks include:

- one quick gate for Python lint, workflow syntax, CI contracts, documentation assets and package builds;
- the tests on macOS and Linux, each on Python 3.10 and 3.14;
- standard-library runtime imports on Python 3.9;
- installation through `install.sh` on Linux;
- a final result that rejects failed, cancelled, missing or unexpectedly skipped checks.

Release callers always run the full shared checks, even for documentation-only release commits. The light path and
cancellation of superseded ordinary CI runs do not bypass or cancel a release caller's checks. See [CI](ci.md).

These checks use fake model providers; they do not need model API credentials. Real-provider compatibility checks
are a separate, optional nightly workflow and are not release gates.

## Platform targets

- CLI: macOS and Linux, including Linux under WSL2.

## Before publishing

1. Confirm the applicable Microsoft open-source, security, third-party and branding approvals with the maintainers.
2. Review the release diff, update the changelog and keep the CLI and runtime release versions aligned.
3. In repository settings, configure the PyPI trusted publisher for `release.yml` and the `pypi` environment;
   restrict release-tag creation and configure any required environment reviewers. These settings are not created
   by the workflow files.
4. Push the matching `vX.Y.Z` tag only when publication is intended. The workflow re-runs the shared checks,
   verifies the tag against the package version, builds and publishes.
5. On clean target machines, verify installation, sign-in, a small task, interrupt/resume and uninstall.

Do not treat local partial test results as a substitute for the complete release checks.
