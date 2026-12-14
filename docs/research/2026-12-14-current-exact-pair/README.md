# Current exact-wheel Backend/Desktop qualification (2026-12-14)

**Hosted qualification PASS; production/publication HOLD.** Frozen Backend source `42f110481e5647d9e49050b57d367995051ace9a` (engine `0.18.0`) and Desktop `f420aed7eabaa2ec938acf756423c7691c5babc2` (candidate `0.10.0`).

## Immutable evidence

- Unpublished backend release [dry run 49195783647](https://github.com/LevapVeeskela/lv24-seo-optimizer/actions/runs/49195783647): successful; all three publish jobs skipped; qualification receipt says `published=false`. Wheel SHA-256: `e8e2421c5203dd6ef836725438bcb7738266cb15dce240f4fc3a4723c1f2b501` (hosted, not the earlier local wheel).
- [PR 152](https://github.com/LevapVeeskela/lv24-seo-optimizer/pull/152), head `6e319da6302cefada285a35b3c4c1beefd87424d`, [run 49196174303](https://github.com/LevapVeeskela/lv24-seo-optimizer/actions/runs/49196174303): macOS ARM64 and Intel DMGs and Windows exact-wheel installer **3/3 PASS**.
- [PR 153](https://github.com/LevapVeeskela/lv24-seo-optimizer/pull/153), head `7ad8dc6e96cd54a01078b13098e324ff65e32de8`, [run 49197908225](https://github.com/LevapVeeskela/lv24-seo-optimizer/actions/runs/49197908225): DEB/RPM/AppImage extracted native Linux runtime **3/3 PASS**.
- Both PRs had 13/13 checks green and 0 open review threads, were merged. Current Backend main `1b4f08ada963974c773e726d1c01f42120a092bb` only adds workflow SHA-pin changes since the frozen functional source; [CI 49198986093](https://github.com/LevapVeeskela/lv24-seo-optimizer/actions/runs/49198986093) 10/10 PASS.

## Independent evidence reconciliation

All six downloadable platform artifacts and the release receipt were inspected. Each platform `qualification.json` and `build-info.json` matched the exact Backend source and hosted wheel SHA-256 and reported `qualificationOnly=true`: **6/6 provenance matches, 0 mismatches**.

| Platform | Qualified scope and limitations |
| --- | --- |
| macOS ARM64 and Intel | Hosted DMG, extracted engine, codesign check and native window PASS. No physical Mac or notarization. |
| Windows NSIS | Baseline 0.9.9 install, candidate 0.10.0 upgrade, rollback, **test-key** signed check/download/install, uninstall preserving synthetic data PASS. Installer SHA-256 `46ebafed4d910f6b85e4ace0653d7a5afcd4e579c2f578f6872470469b32422e`; no production signing. |
| Linux DEB/RPM/AppImage | Unsigned package extraction, embedded engine digest and version, hosted native window PASS. Embedded engine SHA-256 `e58dacaf4732fce47410103e1a4128982d18cf7f6005b0a6cdea89bafc671c5b`. **No Linux package-manager installation or AppImage FUSE launch**. |

## Remaining gates

- Current-source **native W8 cloud consent** UI Cancel, approval without API keys, zero billing/attempt counters and unchanged synthetic SQLite is NOT established by these installer tests. Earlier W8 native evidence used older source SHAs.
- Current-source W8 offline regressions: Backend 114, Desktop model/UI 12, Desktop Rust cloud-key scope guard 1 all passed. These do not substitute for native W8.
- No real cloud/provider call, production signature/notarization, physical-device install, production deployment or publishing. A hosted PASS verdict is not release authorization.
