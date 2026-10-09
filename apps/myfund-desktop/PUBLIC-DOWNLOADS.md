# Website downloads — 0.2.1

The authenticated New Task home page has a responsive top-right download menu.
It is hidden in conversations and inside the desktop app. No beta labels or
unsigned-installation guidance are displayed in that menu.

Mac uses one Universal DMG for Apple Silicon and Intel. Chromium UA Client Hints
select Windows ARM64/x64 when available. Privacy restrictions, Safari's spoofed
Intel user agent and emulated Windows browsers are not reliable CPU evidence;
unknown Windows architectures retain both explicit choices. Mobile devices are
not labeled as the current desktop device.

## Reproduce and upload

Use Node 24 and install the Web and Desktop locked dependencies. Set
`MYFUND_ELECTRON_CACHE` to a directory containing the official Electron runtime
ZIPs named for the pinned version and both architectures. All four are checked
against Electron's published SHA-256 values before packaging.

```sh
npm run package:public:mac
npm run package:public:win
npm run package:public:site
```

The assembly output is `.artifacts/site-release/0.2.1/site/`. Upload its contents
to the site's frontend distribution root. It includes the actual Web build and
all three installers at `/downloads/myfund/0.2.1/`, plus `SHA256SUMS` and release
metadata. Publish the versioned downloads first, then replace the HTML/assets,
or deploy the whole directory atomically. Do not copy installers into Web
`public/`: that directory is also consumed by the desktop bundler.

The existing MyFund backend static-file route can serve this directory without
backend changes. In a separately hosted setup configure direct file responses
for `/downloads/` before SPA fallback; missing installers must return 404 rather
than HTML. Verify the three URLs, file sizes and checksums after deployment.

## Internal release status

These owner-requested public packages are not distribution-signed or notarized.
The signed macOS release path remains separate and fail-closed. No Gatekeeper,
SmartScreen or browser security protections are disabled. OS-generated prompts
are controlled by the OS, not by this website.

Windows targets Windows 10+ 64-bit; the packaged macOS app declares macOS 13+.
Intel Mac and all Windows 10 variants still require hardware/VM coverage; binary
architecture checks do not substitute for those compatibility tests.

The Web dependency audit is clean. Desktop build tooling has eight moderate
transitive advisories involving `sprintf-js`; its published latest version is
still 1.1.3, so no nonexistent override is applied. Those build dependencies are
excluded from the shipped app archive. Packaging does not certify a zero-risk
or fully hardware-tested release.

## Verified this round

- Web: 2,204 tests passed; desktop shell and public packaging: 61 passed.
- Real homepage layout: Mac current-device detection, pointer outside/Escape
  close, ArrowDown focus; 320px, 360px, 900px and default desktop width checked.
  A cropped menu at narrow widths was fixed before the final build.
- Universal app executable and Electron framework contain x86_64 and arm64.
  DMG checksum verified, mounted read-only, application version 0.2.1 and
  archive checksum checked, Applications shortcut present, then unmounted.
  The final Universal app launched on this Apple Silicon Mac and restored an
  existing account. No paid task or account mutation was performed.
- Windows runtime PE machine fields are x64 (8664) and ARM64 (aa64); both NSIS
  installers built successfully. This round did not reinstall them in Windows.
- All three shipped app archives declare 0.2.1 and exclude node_modules and QA
  source files. Local HTTP downloads returned 200 with the expected binary MIME
  types; their complete byte counts and SHA-256 values match release metadata.
- These are local build/validation results, not a claim that website deployment,
  Google authorization, checkout, Intel hardware or Windows 10 install testing
  was completed in this round.
