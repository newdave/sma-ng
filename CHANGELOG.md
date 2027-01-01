# Changelog

## [3.6.0](https://github.com/newdave/sma-ng/compare/sma-ng-v3.5.1...sma-ng-v3.6.0) (2027-01-01)


### Features

* **notify:** tell Tofa about each converted file ([#409](https://github.com/newdave/sma-ng/issues/409)) ([b8f1af8](https://github.com/newdave/sma-ng/commit/b8f1af872d288bf54e0d8f6f6ae6d270e76ceb21))

## [3.5.1](https://github.com/newdave/sma-ng/compare/sma-ng-v3.5.0...sma-ng-v3.5.1) (2026-12-19)


### Bug Fixes

* **deploy:** restart the systemd unit on Podman Quadlet hosts ([#402](https://github.com/newdave/sma-ng/issues/402)) ([f28ab07](https://github.com/newdave/sma-ng/commit/f28ab07213fac551b2018cbcd0318e244d43f04b))

## [3.5.0](https://github.com/newdave/sma-ng/compare/sma-ng-v3.4.0...sma-ng-v3.5.0) (2026-12-19)


### Features

* **cli:** add a client-only sma that needs no image or container engine ([#398](https://github.com/newdave/sma-ng/issues/398)) ([27fc0ae](https://github.com/newdave/sma-ng/commit/27fc0ae9e8b593e2d78ec3bce19b5cba6734efc5))
* **cli:** queue daemon jobs without following them, and add SMA_DAEMON ([#396](https://github.com/newdave/sma-ng/issues/396)) ([82430f3](https://github.com/newdave/sma-ng/commit/82430f326807924924b0932a12d425cdb1062225))


### Bug Fixes

* **recycle-bin:** share one bin per library with Radarr and Sonarr ([#400](https://github.com/newdave/sma-ng/issues/400)) ([4fc2e4e](https://github.com/newdave/sma-ng/commit/4fc2e4ee16cda4ef124f23b59b25c6116d5c8ae0))
* **verify:** accept outputs that match the source's recorded stream durations ([#399](https://github.com/newdave/sma-ng/issues/399)) ([8782648](https://github.com/newdave/sma-ng/commit/87826482e83f25db7291d474d06e7d82a68333b8))

## [3.4.0](https://github.com/newdave/sma-ng/compare/sma-ng-v3.3.0...sma-ng-v3.4.0) (2026-12-19)


### Features

* **install:** support Podman as well as Docker ([#393](https://github.com/newdave/sma-ng/issues/393)) ([8f3090c](https://github.com/newdave/sma-ng/commit/8f3090c79df9e44687e8fef69040ff4446af465e))


### Documentation

* say the published image is private and needs a ghcr.io login ([#395](https://github.com/newdave/sma-ng/issues/395)) ([9b25078](https://github.com/newdave/sma-ng/commit/9b25078ba986950facae08fe4247ed0d92046af5))

## [3.3.0](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.84...sma-ng-v3.3.0) (2026-12-17)


### Features

* **recycle-bin:** allow per-library-root recycle-bin override, drop atomic copy ([#375](https://github.com/newdave/sma-ng/issues/375)) ([4fce1b5](https://github.com/newdave/sma-ng/commit/4fce1b53f79e856d4183736438ad9b04822e653e))
* **video:** add Vulkan Video encode and decode backend (gpu: vulkan) ([#384](https://github.com/newdave/sma-ng/issues/384)) ([8023572](https://github.com/newdave/sma-ng/commit/802357233c3db82005baecf8244a9d8dae78d0e8))

## [3.2.84](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.83...sma-ng-v3.2.84) (2026-12-13)


### Bug Fixes

* **docker:** start the daemon when /app is not writable by the runtime user ([#377](https://github.com/newdave/sma-ng/issues/377)) ([e82cbb0](https://github.com/newdave/sma-ng/commit/e82cbb06f61df8ee5bc569ac00fab283e7f026ca))

## [3.2.83](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.82...sma-ng-v3.2.83) (2026-12-09)


### Features

* **deploy:** close Plane tasks named in deployed commits after health check ([#371](https://github.com/newdave/sma-ng/issues/371)) ([f3d3a12](https://github.com/newdave/sma-ng/commit/f3d3a12b8e78d14e452d37e20a1929c6246b803b))

## [3.2.82](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.81...sma-ng-v3.2.82) (2026-12-08)


### ⚠ BREAKING CHANGES

* **daemon:** /admin/config (GET, POST) and /admin/nodes/<node_id>/push-config are removed and return 404.

### Features

* **daemon:** remove unused cluster config push endpoints ([#368](https://github.com/newdave/sma-ng/issues/368)) ([d069880](https://github.com/newdave/sma-ng/commit/d069880dd0fe67f836849c7cb2e46720b0d8e7a7))

## [3.2.81](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.80...sma-ng-v3.2.81) (2026-12-08)


### Bug Fixes

* **arr:** apply path-mapping to arr path-fallback media lookup (SMANG-127) ([#363](https://github.com/newdave/sma-ng/issues/363)) ([c1577f6](https://github.com/newdave/sma-ng/commit/c1577f6eb14cca0039c3b4e577c8620e71ff2c50))
* **shell:** keep daemon credentials out of curl argv in post_process scripts (SMANG-124) ([#364](https://github.com/newdave/sma-ng/issues/364)) ([4fb9f21](https://github.com/newdave/sma-ng/commit/4fb9f21958f3e80fb1a2a95aed5c4baf76271584))

## [3.2.80](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.79...sma-ng-v3.2.80) (2026-12-08)


### Bug Fixes

* **daemon:** harden the HTTP server (timeouts, connection cap, cross-site/rebinding, malformed bodies, leaks) ([#355](https://github.com/newdave/sma-ng/issues/355)) ([c479829](https://github.com/newdave/sma-ng/commit/c47982927757c0113ed7f073f90e4134e589c51e))

## [3.2.79](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.78...sma-ng-v3.2.79) (2026-12-08)


### Bug Fixes

* **daemon:** daemon runtime reliability (worker kill, restart, db logs, reload, scanner) ([#354](https://github.com/newdave/sma-ng/issues/354)) ([27600a0](https://github.com/newdave/sma-ng/commit/27600a07064ef305c8d49c351fc0b2d82871afae))

## [3.2.78](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.77...sma-ng-v3.2.78) (2026-12-08)


### Bug Fixes

* **daemon:** harden job DB persistence (log archive, pool, node expiry, startup requeue, IN chunking, path index) ([#356](https://github.com/newdave/sma-ng/issues/356)) ([4ebbb69](https://github.com/newdave/sma-ng/commit/4ebbb690c9038daa1c4f71ef1cd31ac9213f6b46))

## [3.2.77](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.76...sma-ng-v3.2.77) (2026-12-08)


### Bug Fixes

* **config:** safe retention defaults, bounds, URL validation, arr path-mapping ([#350](https://github.com/newdave/sma-ng/issues/350)) ([772e20b](https://github.com/newdave/sma-ng/commit/772e20b6ae4ce12feb4f92693f4fd5dd27adaff5))
* **converter:** geometry order, probe timeout, capability cache, file: inputs ([#349](https://github.com/newdave/sma-ng/issues/349)) ([a387fdb](https://github.com/newdave/sma-ng/commit/a387fdb6db38a83bb3d6744c3ecf49593bb5afae))
* integration HTTP robustness (arr status checks, rename id chain, Plex TLS scope, refresh retry) ([#352](https://github.com/newdave/sma-ng/issues/352)) ([d346db8](https://github.com/newdave/sma-ng/commit/d346db856840e49c4bda94ef6085502ca0ceca33))
* **mediaprocessor:** audio bitrate fallback, hwaccel decoder lookup, subtitle detection, probe reuse ([#353](https://github.com/newdave/sma-ng/issues/353)) ([7895200](https://github.com/newdave/sma-ng/commit/7895200b3aef37d3cf2e16b9196229c52eac5705))
* repair interrupt cleanup and processed archive robustness ([#346](https://github.com/newdave/sma-ng/issues/346)) ([50da4a7](https://github.com/newdave/sma-ng/commit/50da4a71b0ba6dca864f8316667e45c6018e7a43))


### Performance Improvements

* **daemon:** cut repeated work in request paths (SMANG-97) ([#357](https://github.com/newdave/sma-ng/issues/357)) ([294589e](https://github.com/newdave/sma-ng/commit/294589ed4525de91678fd2306613378b991ad673))

## [3.2.76](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.75...sma-ng-v3.2.76) (2026-12-08)


### Bug Fixes

* **shell:** harden trigger, host and GPU scripts; pin ShellCheck ([#347](https://github.com/newdave/sma-ng/issues/347)) ([59926e2](https://github.com/newdave/sma-ng/commit/59926e207330ef13789b2ae88d53d64c17892d8b))

## [3.2.75](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.74...sma-ng-v3.2.75) (2026-12-08)


### Bug Fixes

* **naming:** name renamed files exactly as Sonarr/Radarr would ([#344](https://github.com/newdave/sma-ng/issues/344)) ([0837525](https://github.com/newdave/sma-ng/commit/08375251e310023e80b09b9de5ce2bf856170355))


### Documentation

* docs/configuration.md base.naming; sample regenerated. ([0837525](https://github.com/newdave/sma-ng/commit/08375251e310023e80b09b9de5ce2bf856170355))

## [3.2.74](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.73...sma-ng-v3.2.74) (2026-12-07)


### Bug Fixes

* **cli:** never run sma convert beside a running daemon's queue ([#342](https://github.com/newdave/sma-ng/issues/342)) ([3190e6c](https://github.com/newdave/sma-ng/commit/3190e6c7e2eb35df6b4c40e23e5fee69bfb14310))

## [3.2.73](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.72...sma-ng-v3.2.73) (2026-12-07)


### Bug Fixes

* **subtitles:** count an English sidecar before relaxing languages ([#339](https://github.com/newdave/sma-ng/issues/339)) ([21884d1](https://github.com/newdave/sma-ng/commit/21884d1cb153c524d24a62a0d5ad6392e1200f13))

## [3.2.72](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.71...sma-ng-v3.2.72) (2026-12-07)


### Bug Fixes

* **video:** warn when strip-dolby-vision cannot strip a copied stream ([#335](https://github.com/newdave/sma-ng/issues/335)) ([5403883](https://github.com/newdave/sma-ng/commit/54038836074e9dcb8c39d6c1f8239d866b5be239))


### Documentation

* troubleshooting.md and configuration.md list the new case. ([5403883](https://github.com/newdave/sma-ng/commit/54038836074e9dcb8c39d6c1f8239d866b5be239))

## [3.2.71](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.70...sma-ng-v3.2.71) (2026-12-07)


### Bug Fixes

* **video:** keep -strict unofficial when strip-dolby-vision cannot strip non-HEVC/AV1 output ([#332](https://github.com/newdave/sma-ng/issues/332)) ([6837cf8](https://github.com/newdave/sma-ng/commit/6837cf8424e8a09569515daafd64e9576b3c8f68))

## [3.2.70](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.69...sma-ng-v3.2.70) (2026-12-07)


### Documentation

* deployment.md (tags, CI flow, build caching) and README image tags. ([95f3eda](https://github.com/newdave/sma-ng/commit/95f3edade106ea60d7b040a6f00b178ff42d8db1))

## [3.2.69](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.68...sma-ng-v3.2.69) (2026-12-07)


### Features

* **video:** add strip-dolby-vision to drop DV and keep the base layer ([828e706](https://github.com/newdave/sma-ng/commit/828e70646a286c5c4414554d0527ace1a78f7b0e))
* **video:** add strip-dolby-vision to drop DV and keep the base layer ([#323](https://github.com/newdave/sma-ng/issues/323)) ([828e706](https://github.com/newdave/sma-ng/commit/828e70646a286c5c4414554d0527ace1a78f7b0e))

## [3.2.68](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.67...sma-ng-v3.2.68) (2026-12-07)


### Bug Fixes

* **ffmpeg:** adapt NVENC presets, fps-mode, h264_omx and numeric opts for FFmpeg 9.1 ([#328](https://github.com/newdave/sma-ng/issues/328)) ([8dcca15](https://github.com/newdave/sma-ng/commit/8dcca156f17d22722999852f27fd01ace0e043ef))

## [3.2.67](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.66...sma-ng-v3.2.67) (2026-12-07)


### Performance Improvements

* cut daemon DB load from job output appends and status polling ([#321](https://github.com/newdave/sma-ng/issues/321)) ([90b2cbb](https://github.com/newdave/sma-ng/commit/90b2cbbce877b0752d7e35ab53b832cdefc941cd))

## [3.2.66](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.65...sma-ng-v3.2.66) (2026-12-07)


### Bug Fixes

* put English audio and subtitles first ([#324](https://github.com/newdave/sma-ng/issues/324)) ([b4382b6](https://github.com/newdave/sma-ng/commit/b4382b6cee9fad7e48141f734e29b615bd9ebddc))

## [3.2.65](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.64...sma-ng-v3.2.65) (2026-12-06)


### Bug Fixes

* rebuild empty hvcC when stream-copying HEVC into MP4 ([#305](https://github.com/newdave/sma-ng/issues/305)) ([b82d24d](https://github.com/newdave/sma-ng/commit/b82d24df707a0e1de4f485eb6405cf68bc9ef0f5))


### Documentation

* docs/troubleshooting.md [output-verify] bullet now states 1 to 23 bytes. ([b82d24d](https://github.com/newdave/sma-ng/commit/b82d24df707a0e1de4f485eb6405cf68bc9ef0f5))

## [3.2.64](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.63...sma-ng-v3.2.64) (2026-12-06)


### Bug Fixes

* **deploy:** run local-config helpers with the venv Python ([#314](https://github.com/newdave/sma-ng/issues/314)) ([103f615](https://github.com/newdave/sma-ng/commit/103f61598dad7427ba96ca719bf0a7fef8b99a5c))

## [3.2.63](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.62...sma-ng-v3.2.63) (2026-12-06)


### Bug Fixes

* **ci:** move latest to the release image ([#300](https://github.com/newdave/sma-ng/issues/300)) ([4d649ea](https://github.com/newdave/sma-ng/commit/4d649eaf3909a3de1afb1439f9349f0a189160ec))

## [3.2.62](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.61...sma-ng-v3.2.62) (2026-11-29)


### Bug Fixes

* **naming:** keep {tmdb-N} and {edition-X} tags in renamed movies ([#301](https://github.com/newdave/sma-ng/issues/301)) ([205e8a5](https://github.com/newdave/sma-ng/commit/205e8a52b466533d020a450518b5e1819ddd1eea))

## [3.2.61](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.60...sma-ng-v3.2.61) (2026-11-27)


### Features

* serve API reference and mise tasks in dashboard docs ([#286](https://github.com/newdave/sma-ng/issues/286)) ([b9d9390](https://github.com/newdave/sma-ng/commit/b9d9390b3b002e51b0131297913d4a1dda94d866))

## [3.2.60](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.59...sma-ng-v3.2.60) (2026-11-27)


### Documentation

* serve and lint every wiki page ([#283](https://github.com/newdave/sma-ng/issues/283)) ([fe586a8](https://github.com/newdave/sma-ng/commit/fe586a8bc77bb512e6b08221b9b2c81251f9ff13))

## [3.2.59](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.58...sma-ng-v3.2.59) (2026-11-27)


### Documentation

* refresh daemon guide and OpenAPI spec ([#285](https://github.com/newdave/sma-ng/issues/285)) ([de08236](https://github.com/newdave/sma-ng/commit/de08236c500e46ccfec836f012c2d2899b87c449))

## [3.2.58](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.57...sma-ng-v3.2.58) (2026-11-27)


### Documentation

* refresh overview, architecture, contributing, triggers and coverage pages ([#282](https://github.com/newdave/sma-ng/issues/282)) ([91775ff](https://github.com/newdave/sma-ng/commit/91775ffbc7c375e3540ee31ecaff6a6907505023))

## [3.2.57](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.56...sma-ng-v3.2.57) (2026-11-27)


### Documentation

* refresh getting-started, hardware, integrations, library-audit and troubleshooting guides ([#287](https://github.com/newdave/sma-ng/issues/287)) ([69294d6](https://github.com/newdave/sma-ng/commit/69294d63766b272c63111ac632cc5431d33d05e6))

## [3.2.56](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.55...sma-ng-v3.2.56) (2026-11-26)


### Bug Fixes

* resolve Sonarr/Radarr series by id or library path before rescan ([#290](https://github.com/newdave/sma-ng/issues/290)) ([2f9474a](https://github.com/newdave/sma-ng/commit/2f9474a6db7e6db4cd5149912f2b3a2435984191))

## [3.2.55](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.54...sma-ng-v3.2.55) (2026-11-26)


### Features

* **daemon:** make the recycle-bin cleanup interval configurable ([7e9e569](https://github.com/newdave/sma-ng/commit/7e9e569d28a2c7610b6396c281caab825cd57ee9))


### Bug Fixes

* retry a failed Sonarr/Radarr rescan once before importing ([23e1e23](https://github.com/newdave/sma-ng/commit/23e1e233b76b587e02e1989c8cbaeee59779eefa))

## [3.2.54](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.53...sma-ng-v3.2.54) (2026-11-23)


### Features

* show source/output file sizes and shrink or growth per job ([f6e1cc1](https://github.com/newdave/sma-ng/commit/f6e1cc1d07c1914d4f2c47cafd4ce947842b8a8a))

## [3.2.53](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.52...sma-ng-v3.2.53) (2026-11-23)


### Documentation

* bring configuration and migration guides in line with the schema ([#281](https://github.com/newdave/sma-ng/issues/281)) ([a807f74](https://github.com/newdave/sma-ng/commit/a807f74567169a586aadec976763985409d1ecbb))
* prune shipped planning docs and move open plans to Plane ([#280](https://github.com/newdave/sma-ng/issues/280)) ([cd21be4](https://github.com/newdave/sma-ng/commit/cd21be4695ed1cc796ca7299255a7d3dd5cd8070))

## [3.2.52](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.51...sma-ng-v3.2.52) (2026-11-23)


### Bug Fixes

* treat low_power and async_depth as shared QSV/VAAPI flags ([#275](https://github.com/newdave/sma-ng/issues/275)) ([040ce02](https://github.com/newdave/sma-ng/commit/040ce021d71739c3d290709f929a09accfd4248e))

## [3.2.51](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.50...sma-ng-v3.2.51) (2026-11-23)


### Bug Fixes

* confine request paths and config override to trusted roots (CodeQL py/path-injection) ([#273](https://github.com/newdave/sma-ng/issues/273)) ([03ea714](https://github.com/newdave/sma-ng/commit/03ea714853ceac47e6d14c8f9639c4c86d201b92))
* reuse an API key saved by another page instead of prompting again ([#269](https://github.com/newdave/sma-ng/issues/269)) ([2989704](https://github.com/newdave/sma-ng/commit/29897046f6393fa53a2001916916a0201af00df1))


### Performance Improvements

* bound ffmpeg stderr capture, read in chunks, probe source once per ladder ([#272](https://github.com/newdave/sma-ng/issues/272)) ([ce3a033](https://github.com/newdave/sma-ng/commit/ce3a03375a796ead267f2da3e53f55d983f6e2c9))

## [3.2.50](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.49...sma-ng-v3.2.50) (2026-11-23)


### Features

* keep lifetime job totals across job deletion ([#268](https://github.com/newdave/sma-ng/issues/268)) ([43fd820](https://github.com/newdave/sma-ng/commit/43fd820092e9cc0323327e6df5b305c56bc40568))

## [3.2.49](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.48...sma-ng-v3.2.49) (2026-11-23)


### Bug Fixes

* keep job history forever unless retention is set explicitly ([#260](https://github.com/newdave/sma-ng/issues/260)) ([27dde48](https://github.com/newdave/sma-ng/commit/27dde485596ad4e8122f8578de9a2950b1c3a677))
* let wiki:publish prune renamed pages ([#259](https://github.com/newdave/sma-ng/issues/259)) ([ce7e9f3](https://github.com/newdave/sma-ng/commit/ce7e9f398a0990adefb0d5ff391185149b6f3a7c))

## [3.2.48](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.47...sma-ng-v3.2.48) (2026-11-22)


### Documentation

* prune planning docs, index README, merge deploy pages (SMANG-37) ([#257](https://github.com/newdave/sma-ng/issues/257)) ([b0b5c43](https://github.com/newdave/sma-ng/commit/b0b5c432182e55f176bcf54d0c312857886f395b))

## [3.2.47](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.46...sma-ng-v3.2.47) (2026-11-22)


### Bug Fixes

* **deps:** sync requirements files with pyproject after the python-runtime bump ([#247](https://github.com/newdave/sma-ng/issues/247)) ([1a29f3b](https://github.com/newdave/sma-ng/commit/1a29f3b6957d72b284499f33e3251a88841474c2))

## [3.2.46](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.45...sma-ng-v3.2.46) (2026-11-22)


### Bug Fixes

* updates to claude ([8d4540e](https://github.com/newdave/sma-ng/commit/8d4540eb6a9aca7c7fe27a7aeb6104a2d85800ce))

## [3.2.45](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.44...sma-ng-v3.2.45) (2026-11-22)


### Documentation

* use the master's current address 10.30.10.40 ([#242](https://github.com/newdave/sma-ng/issues/242)) ([2ec543a](https://github.com/newdave/sma-ng/commit/2ec543ada0fda77e8e47d8c479a5fadffa549d4b))

## [3.2.44](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.43...sma-ng-v3.2.44) (2026-11-22)


### Bug Fixes

* **deps:** bump the python-runtime group across 1 directory with 4 updates ([#221](https://github.com/newdave/sma-ng/issues/221)) ([512cb7d](https://github.com/newdave/sma-ng/commit/512cb7dd7e9d2b80224ae9e039f1a5b0fb279297))

## [3.2.43](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.42...sma-ng-v3.2.43) (2026-11-22)


### Bug Fixes

* encode planning (copy fallback, unknown-bitrate quality modes, profile selection, attempt tiers, ladder stops) ([#235](https://github.com/newdave/sma-ng/issues/235)) ([dccb04d](https://github.com/newdave/sma-ng/commit/dccb04d4c0499f97707910d6fd3897e19d6de968))

## [3.2.42](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.41...sma-ng-v3.2.42) (2026-11-22)


### Bug Fixes

* **ci:** bump bandit so its plugins load on the CI Python ([#232](https://github.com/newdave/sma-ng/issues/232)) ([5675355](https://github.com/newdave/sma-ng/commit/567535529c4594eda0313b9c9f877b769a738537))

## [3.2.41](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.40...sma-ng-v3.2.41) (2026-11-22)


### Bug Fixes

* daemon worker job safety (shutdown requeue, claim tokens, DB error recovery, telemetry) ([#230](https://github.com/newdave/sma-ng/issues/230)) ([f03df1d](https://github.com/newdave/sma-ng/commit/f03df1d8822195b0c58111742edf454d56d1d47b))

## [3.2.40](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.39...sma-ng-v3.2.40) (2026-11-22)


### Bug Fixes

* daemon HTTP security (reload route, health/metrics auth views, webhook arg validation) ([#228](https://github.com/newdave/sma-ng/issues/228)) ([c1753c9](https://github.com/newdave/sma-ng/commit/c1753c96465e8519ed0d10cfee6e932ae0ef3ce9))

## [3.2.39](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.38...sma-ng-v3.2.39) (2026-11-22)


### Bug Fixes

* output safety (recycle failure, stale outputs, bypass numbering, output verification) ([#227](https://github.com/newdave/sma-ng/issues/227)) ([e229180](https://github.com/newdave/sma-ng/commit/e229180e07ca6850264406267ccadac96ad30acf))

## [3.2.38](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.37...sma-ng-v3.2.38) (2026-11-22)


### Bug Fixes

* dedupe queued jobs, schedule job retention, return older job logs ([#224](https://github.com/newdave/sma-ng/issues/224)) ([679d4ee](https://github.com/newdave/sma-ng/commit/679d4ee7b277d83d4d60ca251abeff090c0cb10e))
* renaming and metadata fixes (doubled year, release tags, season audit, quiet misses) ([#223](https://github.com/newdave/sma-ng/issues/223)) ([f171931](https://github.com/newdave/sma-ng/commit/f1719313ccbae4d0afd023a8a56912073642af6f))

## [3.2.37](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.36...sma-ng-v3.2.37) (2026-11-22)


### Bug Fixes

* import after Sonarr/Radarr rescan wait times out ([#222](https://github.com/newdave/sma-ng/issues/222)) ([b9369b2](https://github.com/newdave/sma-ng/commit/b9369b20a50efe7290ea88228848f6e72286a8b1))

## [3.2.36](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.35...sma-ng-v3.2.36) (2026-11-04)


### Features

* **cli:** add sma status and a latest-release check to sma version ([777814e](https://github.com/newdave/sma-ng/commit/777814e4acbb4601ff7084841a35c8841c1e2656))
* **video:** add video.max-fps to cap the output frame rate ([5f2899f](https://github.com/newdave/sma-ng/commit/5f2899fd4c12db4e7ccc4d97c104da6e721036f6))


### Bug Fixes

* **cli:** use the daemon's api-key for the local target over a saved one ([c5bd502](https://github.com/newdave/sma-ng/commit/c5bd502f9ed0b7c288812acc48c27b80f8507e3b))
* **video:** pass qsv.extbrc 1 through on ICQ encodes ([e6e000e](https://github.com/newdave/sma-ng/commit/e6e000e22a80d4ed950c1b9e8abdf846c2a70d2a))

## [3.2.35](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.34...sma-ng-v3.2.35) (2026-10-28)


### Features

* **video:** VBV headroom above max-bitrate and HEVC level clamp ([dc77921](https://github.com/newdave/sma-ng/commit/dc7792127ab35d9edbe1c6c0827943dbc43ec8a5))


### Bug Fixes

* **audio:** keep TrueHD Atmos out of the default MP4 track ([db3e328](https://github.com/newdave/sma-ng/commit/db3e328e897a1afbb32009269b1d742c8b767e3a))
* **video:** never re-encode Dolby Vision profile 5 ([5858031](https://github.com/newdave/sma-ng/commit/58580314e29491a182a7889b1e3e349ae5158d3c))

## [3.2.34](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.33...sma-ng-v3.2.34) (2026-10-28)


### Features

* **agents:** load the FFmpeg skills for FFmpeg prompts in Claude and Codex ([734effb](https://github.com/newdave/sma-ng/commit/734effbeba9e3df2e30fad716731bfc39b0950e3))
* **dev:** add an omnigent agent team (manager, architect, two engineers) ([7ed96b2](https://github.com/newdave/sma-ng/commit/7ed96b28c2a0ac4b8449a8e4bd17208ca812d5dc))
* **dev:** run agent sessions through omnigent with smart routing ([874ff60](https://github.com/newdave/sma-ng/commit/874ff60965a2f3c0c882d57c0f2d311e459762f8))

## [3.2.33](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.32...sma-ng-v3.2.33) (2026-10-28)


### Features

* **ffmpeg:** parse the Dolby Vision profile from stream side data ([9bd1e88](https://github.com/newdave/sma-ng/commit/9bd1e88d45d8b5a0950a0befd7020b26f6ab7b47))
* **repair:** log an ffprobe summary for every file scanned ([711ea80](https://github.com/newdave/sma-ng/commit/711ea805ed0ab9426fa249d6b6c3a2836b09cf26))


### Bug Fixes

* **repair:** keep chapters, DV, hardlinks and the aspect fix intact ([b00feca](https://github.com/newdave/sma-ng/commit/b00feca67fc43eeff8e3727f5508043b4efcd693))

## [3.2.32](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.31...sma-ng-v3.2.32) (2026-10-28)


### Bug Fixes

* **cli:** send the local daemon's api-key to the local target ([92cda5b](https://github.com/newdave/sma-ng/commit/92cda5b8c25363fe0adf757aa5bf48f4af8b679a))

## [3.2.31](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.30...sma-ng-v3.2.31) (2026-10-28)


### Bug Fixes

* **dashboard:** ask for the API key once, in a page dialog, not with prompt() ([2127eec](https://github.com/newdave/sma-ng/commit/2127eec34dfcaaa0a5ae857614131443469d864e))


### Documentation

* daemon.md and the docs index describe the dialog and storage. ([2127eec](https://github.com/newdave/sma-ng/commit/2127eec34dfcaaa0a5ae857614131443469d864e))

## [3.2.30](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.29...sma-ng-v3.2.30) (2026-10-28)


### Bug Fixes

* **build:** local image builds use the Dockerfile's FFmpeg version ([a2c0b30](https://github.com/newdave/sma-ng/commit/a2c0b3054f7608a2cd1481a609cb49f142f98d84))
* **cli:** mount the config directory read-write in throwaway runs ([5d49413](https://github.com/newdave/sma-ng/commit/5d49413e6656e1bb76c78f29340adc58244b18b1))
* repair.py and rename.py no longer write a node_id into sma-ng.yml ([29d0bc7](https://github.com/newdave/sma-ng/commit/29d0bc75664e1662067f01324e60e03df0b4db62))


### Documentation

* CLI quick start no longer calls the config mount read-only. ([5d49413](https://github.com/newdave/sma-ng/commit/5d49413e6656e1bb76c78f29340adc58244b18b1))
* mark the sma CLI container runtime plan complete ([8294592](https://github.com/newdave/sma-ng/commit/8294592c08fb21663c6ab1306d2b0faaccff2605))
* prune the completed sma CLI PRP and task breakdown ([b641428](https://github.com/newdave/sma-ng/commit/b6414286908a351d64fad49ab350b1a2416823ba))

## [3.2.29](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.28...sma-ng-v3.2.29) (2026-10-28)


### ⚠ BREAKING CHANGES

* mise run setup:docker:target and the sma-* alias file no longer exist; use install-smang.sh and the sma command.

### Features

* **cli:** sma daemon manages the long-running daemon container ([3caff49](https://github.com/newdave/sma-ng/commit/3caff4911976e2e56d34b6ea553adad4a188eb60))


### Bug Fixes

* **sma:** keep sma data in the user's home on macOS, never /opt ([213cc01](https://github.com/newdave/sma-ng/commit/213cc012e23833c442b254a9056ceb02ae8f2ccb))


### Documentation

* CLI quick start and docs index state the per-OS default. ([213cc01](https://github.com/newdave/sma-ng/commit/213cc012e23833c442b254a9056ceb02ae8f2ccb))
* CLI quick start gains Running the daemon and the command row. ([3caff49](https://github.com/newdave/sma-ng/commit/3caff4911976e2e56d34b6ea553adad4a188eb60))


### Code Refactoring

* retire the checkout-based Docker installer and alias shim ([09747f9](https://github.com/newdave/sma-ng/commit/09747f9019083e06330efb0629c0c578752b4b86))

## [3.2.28](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.27...sma-ng-v3.2.28) (2026-10-28)


### Features

* **cli:** send sma commands to local or remote daemons ([e2e8e7c](https://github.com/newdave/sma-ng/commit/e2e8e7c7c602e993f9c06db45665e06a38284c34))

## [3.2.27](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.26...sma-ng-v3.2.27) (2026-10-28)


### Features

* **daemon:** job kinds, captured output and node capabilities ([e6daa5b](https://github.com/newdave/sma-ng/commit/e6daa5b260eb45720ed1b063da6d9421220a6a69))
* **daemon:** POST /jobs, job output and /paths endpoints ([ff31765](https://github.com/newdave/sma-ng/commit/ff317657cba20791185e1f2854a61c97911a4b88))

## [3.2.26](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.25...sma-ng-v3.2.26) (2026-10-28)


### Documentation

* tick off the Phase 1 sma CLI release checkpoint ([9bc7baa](https://github.com/newdave/sma-ng/commit/9bc7baa85e4a678027003bfb53e7118233b2ebe1))

## [3.2.25](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.24...sma-ng-v3.2.25) (2026-10-28)


### ⚠ BREAKING CHANGES

* **sma:** sma manual, sma smoke, sma logs and sma status are gone, as are SMA_CONTAINER and SMA_COMPOSE_*. Exit 3 now means Docker is unreachable and 5 means sma and the image differ (run sma upgrade).

### Features

* **cli:** in-image sma client that plans throwaway container runs ([4ed051a](https://github.com/newdave/sma-ng/commit/4ed051ada6fbcfa7b85479539d3391a78b1736f1))
* **install:** one-line installer for the sma command ([168cb04](https://github.com/newdave/sma-ng/commit/168cb0410790e6f212f66ebb6fefc6da342bab29))
* **sma:** run every sma command in a throwaway container ([368f1e7](https://github.com/newdave/sma-ng/commit/368f1e77c4d421dff04d5d62262acb45db5b0140))

## [3.2.24](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.23...sma-ng-v3.2.24) (2026-10-28)


### Documentation

* plan the sma CLI as a container runtime and daemon client ([bdc188a](https://github.com/newdave/sma-ng/commit/bdc188a16254189f11d4af1bbed6509409b59a0f))

## [3.2.23](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.22...sma-ng-v3.2.23) (2026-10-28)


### Bug Fixes

* **docker:** intel-pg maps the whole /dev/dri tree like intel ([296c8e7](https://github.com/newdave/sma-ng/commit/296c8e769c4de9eec68321549c3737e4b7d18dd4))

## [3.2.22](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.21...sma-ng-v3.2.22) (2026-10-28)


### Bug Fixes

* **ci:** build each image platform on a native runner and merge by digest ([c8d2a58](https://github.com/newdave/sma-ng/commit/c8d2a5856016121f8b4c45c0fb6221c139bfd75e))
* **docker:** .env.example sets the variables compose actually reads ([0862caa](https://github.com/newdave/sma-ng/commit/0862caaefbee3be1313723c277446ae4863805bb))


### Documentation

* compose bundles no PostgreSQL; daemon.db_url picks the database ([56f14f6](https://github.com/newdave/sma-ng/commit/56f14f654570cbf66ae4f51104654d5d11d5c6f7))

## [3.2.21](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.20...sma-ng-v3.2.21) (2026-10-28)


### Bug Fixes

* **deps:** bump the python-runtime group across 2 directories with 21 updates ([#194](https://github.com/newdave/sma-ng/issues/194)) ([98b969a](https://github.com/newdave/sma-ng/commit/98b969a73c533d679a0e53a15ee4f6dee01f9770))

## [3.2.20](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.19...sma-ng-v3.2.20) (2026-10-28)


### Bug Fixes

* **docker:** smoke test puts the app root on sys.path so daemon imports ([5f5f5a7](https://github.com/newdave/sma-ng/commit/5f5f5a784ba04b8a6c8255e504d0f2f1f08d435d))

## [3.2.19](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.18...sma-ng-v3.2.19) (2026-10-28)


### Bug Fixes

* **cli:** sma preview never prompts, and manual.py stops instead of looping on closed stdin ([244b1ff](https://github.com/newdave/sma-ng/commit/244b1ff43fd9ef31ec4055bce5771fbb13c77aa7))


### Documentation

* add the sma CLI quick start for running SMA-NG commands from the Docker host ([6e02263](https://github.com/newdave/sma-ng/commit/6e022632cddad847cc35c2ef3c84287d3951d077))
* sma-cli-quickstart.md (next commit) documents both. ([244b1ff](https://github.com/newdave/sma-ng/commit/244b1ff43fd9ef31ec4055bce5771fbb13c77aa7))

## [3.2.18](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.17...sma-ng-v3.2.18) (2026-10-28)


### Bug Fixes

* **ci:** build release images and gate the main image on CI ([e42134a](https://github.com/newdave/sma-ng/commit/e42134a195aa88f2b853eda9680676151f402a6d))


### Documentation

* deployment.md (CI table, release lifecycle, image tags), README tags. ([e42134a](https://github.com/newdave/sma-ng/commit/e42134a195aa88f2b853eda9680676151f402a6d))
* none beyond the deployment.md CI table (next commit). ([ad33e3f](https://github.com/newdave/sma-ng/commit/ad33e3f4a4f61ca89a36c17a966dfb133bd95787))

## [3.2.17](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.16...sma-ng-v3.2.17) (2026-10-28)


### Bug Fixes

* **ci:** release job no longer crashes when no release PR is open ([8152e2b](https://github.com/newdave/sma-ng/commit/8152e2bd3605354d17cc40e76778aa70b4e13fe8))


### Documentation

* deployment.md (rebuilding a release, RELEASE_PLEASE_TOKEN). ([8152e2b](https://github.com/newdave/sma-ng/commit/8152e2bd3605354d17cc40e76778aa70b4e13fe8))

## [3.2.16](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.15...sma-ng-v3.2.16) (2026-10-28)


### ⚠ BREAKING CHANGES

* **deploy:** mise tasks deploy:sync, deploy:mise, deploy:restart, deploy:reload and build:push are removed. Use deploy:setup (once per host), deploy:remote, cluster:reload and cluster:restart; push images through CI.

### Bug Fixes

* **mise:** config:generate sets base.video.gpu; daemon:start honours sma-ng.yml ([83245fe](https://github.com/newdave/sma-ng/commit/83245febaaa50d6d29047afb4aa790ef22bd57ba))


### Code Refactoring

* **deploy:** Docker-only host lifecycle; cluster tasks own restart and reload ([e2e5620](https://github.com/newdave/sma-ng/commit/e2e5620ad457186edeed7792e77c4fe19550987f))

## [3.2.15](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.14...sma-ng-v3.2.15) (2026-10-28)


### Features

* **mise:** generated GitHub wiki, docs checks, release and dependency tasks ([ad3b709](https://github.com/newdave/sma-ng/commit/ad3b709fccb9f7dc411d09f2eb66f209007ee29d))

## [3.2.14](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.13...sma-ng-v3.2.14) (2026-10-28)


### Bug Fixes

* **post-process:** submit samples to /webhook/generic; never run helpers as hooks ([f99c705](https://github.com/newdave/sma-ng/commit/f99c7050065512bd315a3fc43a15b9fdb743634b))


### Documentation

* **agents:** add repair, audit and host CLI paths and the stream-selection rule ([77769af](https://github.com/newdave/sma-ng/commit/77769af0626477aea215f8c0aafc4113e8582e32))
* replace INI-era references with the YAML model and document new tooling ([396e368](https://github.com/newdave/sma-ng/commit/396e368879d22fbe4eebdb58a0725dffc0b8cd36))

## [3.2.13](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.12...sma-ng-v3.2.13) (2026-10-27)


### Features

* **docker:** sma host command, daemon identity for CLI runs, one path per file ([9f3bd08](https://github.com/newdave/sma-ng/commit/9f3bd08793d77ab7ad8a423f12fa58aa291aa8ab))
* strip artwork, unknown and data streams everywhere; rebuild repair on shared rules ([5d2ca7b](https://github.com/newdave/sma-ng/commit/5d2ca7bb9a6c7ffaa7555497d4f4a6e1c31fd1f3))


### Bug Fixes

* **config:** deep-merge profiles, validate bad values, document the schema ([7b7a5ea](https://github.com/newdave/sma-ng/commit/7b7a5ea2b0245e9b81feeb2e72cf9953e2dfccf5))
* **daemon:** enforce job timeouts and keep workers alive through DB errors ([37624d1](https://github.com/newdave/sma-ng/commit/37624d1ad8c9d2e248f07edd9082bd09ba2e8230))
* **daemon:** stop leaking the API key and secrets; harden public endpoints ([0c775f8](https://github.com/newdave/sma-ng/commit/0c775f87e3da5c0398970f7eedd08ef2357a07d6))
* **integrations:** correct arr rename payloads, path matching and trigger failures ([45ed329](https://github.com/newdave/sma-ng/commit/45ed329273157c4b9d3d1c6e41bcf10800ee246c))
* **pipeline:** recover from hardware failures and never overwrite existing output ([9f7d86a](https://github.com/newdave/sma-ng/commit/9f7d86a16a8537a1c2f5961867e125de86c8bc8a))


### Documentation

* library-audit.md, troubleshooting.md; mise media:repair description. ([5d2ca7b](https://github.com/newdave/sma-ng/commit/5d2ca7bb9a6c7ffaa7555497d4f4a6e1c31fd1f3))
* prune completed docker-host-cli PRP ([36bd7bc](https://github.com/newdave/sma-ng/commit/36bd7bce952f5ad93abd541d6706289f79427e51))

## [3.2.12](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.11...sma-ng-v3.2.12) (2026-10-27)


### Features

* always strip cover art from media ([059b125](https://github.com/newdave/sma-ng/commit/059b12533b3a4dbd3b3b048333c37b8065a2d785))

## [3.2.11](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.10...sma-ng-v3.2.11) (2026-10-25)


### Features

* **autoscan:** configurable trigger names for forwarded ARR webhooks ([3ed502c](https://github.com/newdave/sma-ng/commit/3ed502c7004fc5a4fa58e22ac19dc186ea5e3b04))

## [3.2.10](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.9...sma-ng-v3.2.10) (2026-10-25)


### Features

* **daemon:** forward non-Download Sonarr/Radarr webhooks to Autoscan ([76cfe70](https://github.com/newdave/sma-ng/commit/76cfe70977dfbd91d4056f614a2d6b02e2a767a9))
* **deploy:** merge plain-folder daemon.routing rules from local.yml ([388b2c8](https://github.com/newdave/sma-ng/commit/388b2c80dd2de5a67e387dee29e4e9dc995712fc))

## [3.2.9](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.8...sma-ng-v3.2.9) (2026-10-07)


### Bug Fixes

* **metadata:** pass source filename as original so daily shows resolve by air date ([6397dc4](https://github.com/newdave/sma-ng/commit/6397dc4681132dbeb341ed906db021016a47d4ee))

## [3.2.8](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.7...sma-ng-v3.2.8) (2026-10-02)


### Features

* **scripts:** plex-optimize-4k.py queues Plex optimized versions for 4K media ([650b1ec](https://github.com/newdave/sma-ng/commit/650b1ec71e45ffce8491f7b98c5cb1df9d58dda0))

## [3.2.7](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.6...sma-ng-v3.2.7) (2026-10-02)


### Bug Fixes

* **audit:** skip Plex Versions directories by default ([eac5804](https://github.com/newdave/sma-ng/commit/eac580486d9038527145a4a9c8555a1add9bae11))

## [3.2.6](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.5...sma-ng-v3.2.6) (2026-10-02)


### Features

* **audit:** in-place fixes during CLI audit (--repair-hybrid combo, --recycle-failed) ([e66d4c6](https://github.com/newdave/sma-ng/commit/e66d4c633f87dd45c03733b6f5bade6084cbc72f))

## [3.2.5](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.4...sma-ng-v3.2.5) (2026-10-02)


### Bug Fixes

* **dashboard:** select all jobs across pages, not just current page ([cd9f953](https://github.com/newdave/sma-ng/commit/cd9f9535ab72c223d0fd0e9a90aed09ae1d537e5))

## [3.2.4](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.3...sma-ng-v3.2.4) (2026-10-02)


### Features

* **audit:** detect and repair hybrid-aspect (stretched) MP4s ([066ed6b](https://github.com/newdave/sma-ng/commit/066ed6bbcfe083b96efc276e7db087763bca57d3))


### Bug Fixes

* **converter:** default aspect mode to pad instead of stretch ([2e180a8](https://github.com/newdave/sma-ng/commit/2e180a80410934b1935814b75e6d6cadb0476f3b))
* **ffmpeg:** never stretch QSV output to encoder-alignment boundaries ([479d487](https://github.com/newdave/sma-ng/commit/479d4874163381d42ff704fb97e064c9aa96738e))

## [3.2.3](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.2...sma-ng-v3.2.3) (2026-10-01)


### Bug Fixes

* **ffmpeg:** floor-align operator downscale and keep stream keys when unfoldable ([689686b](https://github.com/newdave/sma-ng/commit/689686b59ed2d1927f935ceec04a591a8773aeba))


### Documentation

* max-width row and a troubleshooting entry document the alignment ([689686b](https://github.com/newdave/sma-ng/commit/689686b59ed2d1927f935ceec04a591a8773aeba))

## [3.2.2](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.1...sma-ng-v3.2.2) (2026-10-01)


### Bug Fixes

* **fallback:** classify vf-task graph aborts and widen decode-side rescue ([56855b5](https://github.com/newdave/sma-ng/commit/56855b544be0bcfc2a7519ab44f96aae112277b3))
* **ffmpeg:** harden QSV/VAAPI filter rewrites per args audit ([85713ac](https://github.com/newdave/sma-ng/commit/85713ac011aecfcfd1e4763f2e592de322f5b666))
* **ffmpeg:** repair QSV/VAAPI filter chains for 4K HDR hardware jobs ([eb048cb](https://github.com/newdave/sma-ng/commit/eb048cbf7dd00fc9851f5b0f44a51078911422dc))


### Documentation

* **deployment:** document release PR lifecycle and version propagation ([381a1de](https://github.com/newdave/sma-ng/commit/381a1def617e7609073c0b6ffd3864cfc0a3f408))
* fallback-policy carve-out and troubleshooting ladder updated. ([56855b5](https://github.com/newdave/sma-ng/commit/56855b544be0bcfc2a7519ab44f96aae112277b3))

## [3.2.1](https://github.com/newdave/sma-ng/compare/sma-ng-v3.2.0...sma-ng-v3.2.1) (2026-09-30)


### Bug Fixes

* **ci:** detect release type from PR title so patch auto-merge fires ([f6d600a](https://github.com/newdave/sma-ng/commit/f6d600ab544ceb9dcbc27e6d17ddd0acb932dcfe))
* **release:** pin always-bump-patch versioning as documented ([d6b31d1](https://github.com/newdave/sma-ng/commit/d6b31d13e921b9be12cab66f6c2388a6c6431dfd))

## [3.2.0](https://github.com/newdave/sma-ng/compare/sma-ng-v3.1.0...sma-ng-v3.2.0) (2026-09-30)


### Features

* **claim:** per-profile priority weight (closes PRP) ([37b4c29](https://github.com/newdave/sma-ng/commit/37b4c29ff61ec18d32cbf663cc6b8c28797383f5))
* **converter:** add force-reencode to rebuild video instead of copying ([a739e27](https://github.com/newdave/sma-ng/commit/a739e273ae75e58dfe4bcdb0c79f2c6b3cb82de4))
* **daemon:** expose version and git commit on /health and /status ([14bd575](https://github.com/newdave/sma-ng/commit/14bd575a49a7d38751c7b10759130ce2b85c95a9))
* **daemon:** surface version in webui and CLI, add changelog docs page ([244d2f5](https://github.com/newdave/sma-ng/commit/244d2f589c2e10b6d28a2f2cc65a30b1fd951528))
* **daemon:** weighted concurrency budget (closes PRP) ([69a4772](https://github.com/newdave/sma-ng/commit/69a4772be7d77b6e501abba16d60a37cecd768df))
* **deploy:** fast-path deploy:docker when image is already current ([cda7ee9](https://github.com/newdave/sma-ng/commit/cda7ee938b9aef6052a869143733a0ae093851d5))
* **deploy:** support multiple library paths per service instance via routes list ([50dcd3f](https://github.com/newdave/sma-ng/commit/50dcd3fc81c9a78ad49cc89158e28062f64afdb6))
* **deploy:** verify recreated container matches registry :latest ([db9c0c9](https://github.com/newdave/sma-ng/commit/db9c0c977f2dabfb998f18c13e3efa7df88aeed3))
* **docker:** upgrade FFmpeg to 8.1.2 ([2e26970](https://github.com/newdave/sma-ng/commit/2e26970971d1d6f395d852ee38f41a41c47a0d47))
* **log:** add thread + job context to all log formatters ([7a86b0c](https://github.com/newdave/sma-ng/commit/7a86b0c337ccdf9251c0c2bccf40ee0485b12ce4))
* **mediaprocessor:** log one-line source media summary at INFO ([b93442f](https://github.com/newdave/sma-ng/commit/b93442fa49e520198122d966580d49f0101a9599))
* **mediaprocessor:** rescue decode-side HW failures with sw-decode + hw-encode ([821f4b8](https://github.com/newdave/sma-ng/commit/821f4b842043e39efb9b8cc32650de6c51c6cb2f))
* **queue:** sort + filter the queue by profile/library, add Profile column ([8606e79](https://github.com/newdave/sma-ng/commit/8606e79ea620fee679a8d94a7e96375549b72ed6))
* **scripts:** cron-friendly pause-transcodes.sh with optional shutdown ([d9831e5](https://github.com/newdave/sma-ng/commit/d9831e5874a0b86de5991ba1184db2c5beb96304))
* **video:** quality-governed rate control for forced re-encodes ([457229d](https://github.com/newdave/sma-ng/commit/457229d8cbd05609c0e56ea8409e0eb64445b50a))


### Bug Fixes

* **cap:** backfill request_profile on every requeue path ([ba16bfc](https://github.com/newdave/sma-ng/commit/ba16bfc4f2e67b3c2136d02eb3e9889ac4f34212))
* **cap:** derive profile from args so cap actually enforces ([461fbb2](https://github.com/newdave/sma-ng/commit/461fbb25a7ac514c1e017c23c78ca7faae6de8f0))
* **daemon:** pass --job-id to the manual.py subprocess so ffmpeg stderr is ingested ([997e7cd](https://github.com/newdave/sma-ng/commit/997e7cd90d2b2a6e5f083881a656183a077a2b4f))
* **daemon:** serialise profile-cap claims + clear output-dir at startup ([d419084](https://github.com/newdave/sma-ng/commit/d41908449c271cf93ecbb3faac70d6b906de6b8b))
* **docker:** pin nv-codec-headers to n13.0.19.0 ([81b4e23](https://github.com/newdave/sma-ng/commit/81b4e23d3edca9f0a188f50ec64771128f67028f))
* **docker:** ship operator docs and CHANGELOG.md in the image so /docs works ([95cb7c3](https://github.com/newdave/sma-ng/commit/95cb7c340e354f9cfb950e0fc38b35421b19db6b))
* **failures:** require bitmap+text context for image_subtitle_to_text diagnosis ([7f3dc61](https://github.com/newdave/sma-ng/commit/7f3dc615c8d87f5d499275f5b47f66b93f501358))
* **mediaprocessor:** also upgrade 8-bit profile to 10-bit for 10-bit output ([ff72386](https://github.com/newdave/sma-ng/commit/ff72386c36707643ba80401b587babe1bc981ba6))
* **mediaprocessor:** downgrade 10-bit profile to 8-bit sibling for 8-bit output ([5cbce46](https://github.com/newdave/sma-ng/commit/5cbce46d31ed77ce4f73d20b18ca12a1bf50da47))
* **mediaprocessor:** downmix 7.1 audio for encoders capped at 5.1 ([98b2beb](https://github.com/newdave/sma-ng/commit/98b2beb2127567e915142b9742a2a6f51f509d6a))
* **mediaprocessor:** only allow video, audio, and text-subtitle streams into output ([d20840c](https://github.com/newdave/sma-ng/commit/d20840cdeccab781d2f7ac66e701b494c6672fba))
* **mediaprocessor:** stop hw_alt tier duplicating -filter_hw_device ([3cb1921](https://github.com/newdave/sma-ng/commit/3cb1921af25067ef89a695fc8a052e5e029ba792))
* **mediaprocessor:** stop hw_alt tier duplicating the VAAPI device init ([8e0d265](https://github.com/newdave/sma-ng/commit/8e0d2656ad85f6902c909fb57f7b7dcc4072ec9b))
* **metadata:** recover daily-series episodes across TMDB seasons by air date ([049c4c7](https://github.com/newdave/sma-ng/commit/049c4c79b7ae38fe3e00c113fec8e8bc33836361))
* **naming:** name daily-series episodes by air date so Sonarr can rematch them ([d856b79](https://github.com/newdave/sma-ng/commit/d856b795170f9511faab333240273fada760f702))
* **rename:** handle guessit multi-episode lists in season/episode checks ([af03321](https://github.com/newdave/sma-ng/commit/af0332169e330db71da0ee89a5261f3e9f6ece6f))
* **rename:** keep air-date names when episode number came from air-date lookup ([9600aef](https://github.com/newdave/sma-ng/commit/9600aefc19dadb96c9eeb6da7db66e4bccdde2cc))
* **subtitles:** auto-detect sidecar encoding instead of dropping non-UTF-8 srt files ([bb25d77](https://github.com/newdave/sma-ng/commit/bb25d774b2b035609bb1fb6c5e43b05ba5115766))


### Documentation

* **configuration:** document converter.fallback-policy enum ([d031042](https://github.com/newdave/sma-ng/commit/d031042eea872d0f471ac8511c851d9a8db38dad))
* **configuration:** GOP tuning guidance for seeking and trick-play ([a5fe9af](https://github.com/newdave/sma-ng/commit/a5fe9afbf6aa2accec5bd27a6f6468864fa69f56))
* **prp:** per-profile priority weight — PRP + task breakdown ([817dec3](https://github.com/newdave/sma-ng/commit/817dec3a2dfb5901ff25c6d619ed245eac08f015))
* **prp:** weighted concurrency budget — brainstorm + PRP ([e2f7bb7](https://github.com/newdave/sma-ng/commit/e2f7bb79ecff5ded10d14814041b4014e7c1c987))
* **sample:** hq profile illustrative extra-hw-frames=80 + lookahead=60 ([4becc68](https://github.com/newdave/sma-ng/commit/4becc6808441e856dfbe42420f1b6975471d8231))
* **webhook:** document profile and force flags in sma-webhook.sh usage ([2df5efc](https://github.com/newdave/sma-ng/commit/2df5efcdeaf4af667c6087aab7db4ae4702634df))

## [3.1.0](https://github.com/newdave/sma-ng/compare/sma-ng-v3.0.0...sma-ng-v3.1.0) (2026-05-24)


### Features

* **daemon:** per-profile cluster-wide concurrency cap ([ab2ad73](https://github.com/newdave/sma-ng/commit/ab2ad7370cabfc53071af7d4e585e25b6dbbc958))
* **metrics:** expand failure categorization + Prometheus exposition ([8920136](https://github.com/newdave/sma-ng/commit/8920136e3c6b63d2042693beda07fd2da51bf5a8))
* **plex:** refreshPlex iterates every configured Plex instance ([c72ca99](https://github.com/newdave/sma-ng/commit/c72ca9914114d81a21e6c2dafdc0082c291b7f72))
* **storage:** janitor thread + output-dir capacity metrics ([7472a94](https://github.com/newdave/sma-ng/commit/7472a94b511b41d984a8598bd7b46d99ca065273))
* **storage:** schema + metrics scaffolding for output-dir janitor ([0da3029](https://github.com/newdave/sma-ng/commit/0da3029d1a8d313d92e5faf597c2bdec4791e8a3))
* **worker:** preflight output-filesystem capacity gate ([027bea9](https://github.com/newdave/sma-ng/commit/027bea995c8f342259b845303af6267aae670f24))


### Bug Fixes

* **avcodecs:** QSV/VAAPI codecs emit safe[params] tokens with safety filter ([bfc92e5](https://github.com/newdave/sma-ng/commit/bfc92e5d60175e7b827981353228d44a4c852320))
* **deploy:** stamp_daemon profiles authoritative-mode + doc refresh ([7421aea](https://github.com/newdave/sma-ng/commit/7421aeac0c0a9ccf61b10fc76ef62b5df58b209c))
* **docker:** add prometheus-client to setup/requirements.txt ([146d088](https://github.com/newdave/sma-ng/commit/146d088ac49f85cf715a6d91b8693e0c313e6245))


### Documentation

* **claude:** activation routing table + trigger-rich skill descriptions ([94651a5](https://github.com/newdave/sma-ng/commit/94651a532eaab31db6d19048088a388d48828d9e))
* **prp:** blueprint output storage management (preflight gate + janitor) ([f7f4bcb](https://github.com/newdave/sma-ng/commit/f7f4bcb0ec9b8917c6eb4b9c627028ff736d2a62))

## [3.0.0](https://github.com/newdave/sma-ng/compare/sma-ng-v2.4.0...sma-ng-v3.0.0) (2026-05-21)


### ⚠ BREAKING CHANGES

* **config:** replace software-fallback bool with fallback-policy enum
* daemon and Docker runtime configuration no longer reads SMA_* environment variables. Configure daemon settings in sma-ng.yml or explicit CLI flags, and use the renamed non-SMA helper variables for trigger scripts and compose interpolation.

### Features

* **config:** config:show --input &lt;file&gt;, typed-vs-string conflict check ([17649c4](https://github.com/newdave/sma-ng/commit/17649c4aca2b6be0121d5a0140f9f91bed300f27))
* **config:** config:show/validate default to synthesize; pretty-printed FFmpeg preview ([b291338](https://github.com/newdave/sma-ng/commit/b2913386b50aeba6edde43a4fb7e18258e2dbb19))
* **config:** nested VAAPISettings overlay + FallbackPolicy.HW_ALT ([ff98415](https://github.com/newdave/sma-ng/commit/ff98415fecf7cbf0dc081e5c14afdf13c845b6a7))
* **config:** replace software-fallback bool with fallback-policy enum ([d24946a](https://github.com/newdave/sma-ng/commit/d24946aaa228b4abfab12c46d92068b2ec2aa036))
* **daemon:** expose GET /jobs/&lt;id&gt;/ffmpeg-stderr endpoint ([40f47c3](https://github.com/newdave/sma-ng/commit/40f47c3ee5081d4e14471184b2474dd940f3c234))
* **daemon:** ingest ffmpeg stderr sidecars into the job DB on failure ([53e0452](https://github.com/newdave/sma-ng/commit/53e04527ba2307f8bb386d57be3996f184bc5499))
* **daemon:** store ffmpeg stderr blob in the jobs table ([c730af4](https://github.com/newdave/sma-ng/commit/c730af4012cff4ca63895c407b0975335875f1f4))
* **daemon:** surface gpu_status, capabilities, and fallback counters on /health ([783207b](https://github.com/newdave/sma-ng/commit/783207b236a1cc1903e6678b9e89e1badab85b9b))
* **deploy:** _defaults cascade for hosts + services; add config:show task ([9e91d06](https://github.com/newdave/sma-ng/commit/9e91d0600a4de8ffd359661118e503abe35afa83))
* **deploy:** build sma-ng.yml locally and recreate Docker via deploy:remote ([a963a0b](https://github.com/newdave/sma-ng/commit/a963a0b5cc764913046604e7e8064e2fd89b5331))
* **docker:** declarative /dev/dri permissions via group_add; gate entrypoint GID fix-up ([1b36698](https://github.com/newdave/sma-ng/commit/1b366987cc81ac069091b8b6356f8ea9ac406103))
* make daemon worker count configurable via sma-ng.yml and SMA_WORKERS ([5fda9be](https://github.com/newdave/sma-ng/commit/5fda9be1a83a05eb82c7bafb70a57df877d7afbc))
* **media:** hw_alt fallback tier — hevc_qsv -&gt; hevc_vaapi with QSV decode preserved ([457e9fa](https://github.com/newdave/sma-ng/commit/457e9fafcd39a0d35de221f4e60897c44c025181))
* **media:** ReadSettings reads typed qsv/vaapi fields per active encoder ([71b82d4](https://github.com/newdave/sma-ng/commit/71b82d439127009fb15e52603999d1ddbfdff500))
* **processor:** add ffmpeg failure taxonomy and parser ([73c3bcf](https://github.com/newdave/sma-ng/commit/73c3bcf70e9abc605ebf47944bdafdcc948469d0))
* remove SMA env runtime configuration ([fde2b49](https://github.com/newdave/sma-ng/commit/fde2b4991a2d7c39f444ce3ed61c55c6c1094803))
* **routing:** add daemon.strict-routing to refuse unmatched paths ([e427039](https://github.com/newdave/sma-ng/commit/e427039c90e35493abd1081a134e9188edbbf902))
* **schema:** codec-parameters list-form + services._defaults cascade ([549cf5c](https://github.com/newdave/sma-ng/commit/549cf5c315c38917d2e19fd0488ef6f27fcec4c3))
* **schema:** split codec-parameters into qsv/vaapi typed subblocks ([95cae0b](https://github.com/newdave/sma-ng/commit/95cae0b83931c797a6d41904b497b7c1ad5b7e5e))
* **scripts:** add hardware capability probe ([3f7ea6e](https://github.com/newdave/sma-ng/commit/3f7ea6ec84f23f58e099823ed6ea23390b7a43b1))
* **scripts:** config:validate — flag misconfigs, unknown keys, encoder leaks ([c61a4d1](https://github.com/newdave/sma-ng/commit/c61a4d133314e9a426577bd44a634efa9f5e5a3e))
* **transcode:** extend ffmpeg failure classifier with 11 more causes ([b85eb8e](https://github.com/newdave/sma-ng/commit/b85eb8e0fa7522b9ef3c680717d8be63e4b5ac12))
* **transcode:** structured ffmpeg failure diagnosis with hypotheses ([5290b2f](https://github.com/newdave/sma-ng/commit/5290b2fe11384f14efcc18f84868a3a4bc685924))


### Bug Fixes

* **cluster:** preserve approval_status across daemon restarts ([77e5215](https://github.com/newdave/sma-ng/commit/77e52154afb1ca606ffba991d0368996fb9fa27e))
* **config:** config:show --input survives unreadable sources, reports why ([3578fea](https://github.com/newdave/sma-ng/commit/3578feae861fb6ba145cc0b2c74bf6e997671b8c))
* **config:** treat bare-int chmod as octal digits, not decimal mode bits ([a465d06](https://github.com/newdave/sma-ng/commit/a465d0689c2238122b19777caa70f4cea952417f))
* **daemon:** prevent hw probe from creating MagicMock/ directory in tests ([1105604](https://github.com/newdave/sma-ng/commit/1105604aebbdce8374f538a5344e105d3d3e920b))
* **daemon:** write ffmpeg stderr sidecars to a deterministic path ([86dd8db](https://github.com/newdave/sma-ng/commit/86dd8db4054e56a65d5f09a026a72f226891b016))
* **deploy:** make services.&lt;type&gt; authoritative against setup/local.yml ([97a682f](https://github.com/newdave/sma-ng/commit/97a682f8eaf288895857d9664bc74d902ee753a1))
* **deploy:** restore source lib.sh pattern and re-add ffmpeg_dir to init_host_context ([17fef63](https://github.com/newdave/sma-ng/commit/17fef63719e8fc7ae632ddf05d53d3f60c894e47))
* **diagnose:** classify QSV "Invalid FrameType" as pix_fmt mismatch ([f07ebe7](https://github.com/newdave/sma-ng/commit/f07ebe71a7d0ff86a853a3b6a8569b7ae8f0f4c0))
* install docker build backend in venv ([9ad8f9f](https://github.com/newdave/sma-ng/commit/9ad8f9fda5121045837129d5105b48b4313ce250))
* **media:** log media-server refresh failures at WARNING, not exception ([1cadd12](https://github.com/newdave/sma-ng/commit/1cadd12513e09bff7d6ac7af43830379dc1dcb69))
* **qsv:** force vpix_fmt=yuv420p when SDR coerce drops main10-&gt;main ([aa498f4](https://github.com/newdave/sma-ng/commit/aa498f4fed8e0fb701b2f98b873278c685af649a))
* **qsv:** translate yuv420p/10le to nv12/p010le for scale_qsv format= ([f2a1809](https://github.com/newdave/sma-ng/commit/f2a1809bc86bba297f761ba83df486d0f2f6cc47))
* **routing:** fan plex/jellyfin/emby into every routing rule ([c693aa2](https://github.com/newdave/sma-ng/commit/c693aa22ddfab49cfd1e2e0d5118938ce46b17c1))
* **scripts:** config:show auto-detects source so it works without a deploy ([543d72f](https://github.com/newdave/sma-ng/commit/543d72fac774a82b2b041b523c0b02eb73519c83))
* switch pg profiles to external db URLs ([9a1b62d](https://github.com/newdave/sma-ng/commit/9a1b62d07252e1bb989fe47241d6e4e88d3e2895))
* **transcode:** auto -strict experimental for opus/dts in mp4 ([be6c535](https://github.com/newdave/sma-ng/commit/be6c5359318d17d9f988d108d1a2fc6429712077))
* **transcode:** auto-resample high-rate audio for aac/opus encoders ([4f17f77](https://github.com/newdave/sma-ng/commit/4f17f77bb2e51c679af48310d0d247962a6edfe5))
* **transcode:** cap b-frames and ref-frames to profile limits ([7c4fc1c](https://github.com/newdave/sma-ng/commit/7c4fc1ca0dc613ef913f1f5cc0e639b0b3b667d6))
* **transcode:** clamp audio bitrate to source on same-codec re-encode ([251cd05](https://github.com/newdave/sma-ng/commit/251cd0553dbc385acfa753d60547c90a502a10ef))
* **transcode:** drop attachment streams when output is mp4 ([a8c404a](https://github.com/newdave/sma-ng/commit/a8c404a6875725792df950d6883786fdc9715738))
* **transcode:** pad QSV surfaces to mod16 and never up-tag SDR as HDR ([c604df8](https://github.com/newdave/sma-ng/commit/c604df8f76cfe1ced5dd81784b19af9a330ae9d7))
* **transcode:** pin vpp_qsv output format to prevent pink/magenta frames ([fca358c](https://github.com/newdave/sma-ng/commit/fca358c8f2b3fa3c59f269108a9a1cf719f43701))
* **transcode:** preserve PTS/DTS on VFR Matroska to mp4 remux ([ba667a3](https://github.com/newdave/sma-ng/commit/ba667a32bef47814b75810b32611e9470d59e3b1))
* **transcode:** preserve QSV GPU pipeline and stop tagging SDR as HDR10 ([a919245](https://github.com/newdave/sma-ng/commit/a91924592c57423bc72c55e9e77c00dd232dc473))
* **transcode:** skip image subs targeting text-only output codecs ([95cf9cf](https://github.com/newdave/sma-ng/commit/95cf9cf02c7bc92b318f986ca0b029db72844f2f))
* **transcode:** soft-cap video bitrate at 1.2x source on same-family re-encode ([25a2f7d](https://github.com/newdave/sma-ng/commit/25a2f7db3ec0b57de5f94c9a1bdb2312a8410f29))
* **transcode:** stop applying HD crf-profiles to 2160p sources ([c749d1f](https://github.com/newdave/sma-ng/commit/c749d1f7cfae97aa6ca67dfa26399b51c663fe3b))
* **transcode:** use mod-32 alignment for QSV 10-bit output ([19a6c08](https://github.com/newdave/sma-ng/commit/19a6c08768290cbfdbaa1955d1ecb5b6d97146f0))
* Updates to deployment scripting ([44cf07d](https://github.com/newdave/sma-ng/commit/44cf07d85a3052864e44157b0b6a8dcfe9403fd5))


### Documentation

* add QSV pipeline Phase 1 brainstorm, PRP, and task breakdown ([d60415d](https://github.com/newdave/sma-ng/commit/d60415d394a24cb1a15e79a874e0559b2c6043e0))
* **claude:** carve out exception for in-flight PRPs and task breakdowns ([31abee1](https://github.com/newdave/sma-ng/commit/31abee1aca3e97ce213e738f0b782789dcb0cea1))
* cover qsv/vaapi typed subblocks + config:show/config:validate tasks ([7f2db8c](https://github.com/newdave/sma-ng/commit/7f2db8ce29cfc9744d9be277e9aa3a1602ba10fc))
* document Phase 1 — fallback policy, capability probe, /health additions, declarative GPU perms ([19c6c3a](https://github.com/newdave/sma-ng/commit/19c6c3a8c9e84e3686cd6de58dc25d9e98d4cb06))
* mark completed PRPs/task lists with status banners and tick checklists ([f4450f2](https://github.com/newdave/sma-ng/commit/f4450f27612958ebd2d132c57c9bd405eedba686))
* **prp:** QSV -&gt; VAAPI fallback tier + nested per-encoder config overrides ([0a30a7a](https://github.com/newdave/sma-ng/commit/0a30a7a71faa663d447b2a8bd6aa9e97bc9aa6f7))
* prune shipped PRPs, document strict-routing, enforce doc-with-code rule ([6bd34d1](https://github.com/newdave/sma-ng/commit/6bd34d17dbe9ccc3a198b17df34ce794ade9a3d2))

## [2.4.0](https://github.com/newdave/sma-ng/compare/sma-ng-v2.3.0...sma-ng-v2.4.0) (2026-05-13)


### Features

* Add SQLite database backend for single-node deployments ([a13a476](https://github.com/newdave/sma-ng/commit/a13a4760b702e92ede6fd9eff4fa39be639ad885))
* Default Docker non-pg profiles to SQLite at /data/sma-ng.db ([3a6878e](https://github.com/newdave/sma-ng/commit/3a6878eab3e5bbbea4734f5ae1c9bcd9fbec3fca))

## [2.3.0](https://github.com/newdave/sma-ng/compare/sma-ng-v2.2.0...sma-ng-v2.3.0) (2026-05-13)


### Features

* add docker target setup installer ([926a658](https://github.com/newdave/sma-ng/commit/926a6587bd88f28014286b75a0906f6d6947b214))

## [2.2.0](https://github.com/newdave/sma-ng/compare/sma-ng-v2.1.2...sma-ng-v2.2.0) (2026-05-13)


### Features

* add production redeploy task ([61ea256](https://github.com/newdave/sma-ng/commit/61ea2568f7376ce12c79a88c98db3de2c9731994))

## [2.1.2](https://github.com/newdave/sma-ng/compare/sma-ng-v2.1.1...sma-ng-v2.1.2) (2026-05-10)


### Bug Fixes

* **qsv:** drop av1_qsv from default hwaccel-decoders; clarify auto-fill ([b33e880](https://github.com/newdave/sma-ng/commit/b33e88099043eebb9e19fa05db7f069a81bb5100))

## [2.1.1](https://github.com/newdave/sma-ng/compare/sma-ng-v2.1.0...sma-ng-v2.1.1) (2026-05-10)


### Bug Fixes

* **docker:** install sma-ng metadata in venv so version is reported correctly ([100c6f7](https://github.com/newdave/sma-ng/commit/100c6f7f9ae706c6be7921157fcf36f596cc0402))

## [2.1.0](https://github.com/newdave/sma-ng/compare/sma-ng-v2.0.0...sma-ng-v2.1.0) (2026-05-10)


### Features

* **admin:** show daemon version per node in cluster table ([b0510f9](https://github.com/newdave/sma-ng/commit/b0510f902a2f155f57db46e2ef0a650e382ceeb3))

## [2.0.0](https://github.com/newdave/sma-ng/compare/sma-ng-v1.15.1...sma-ng-v2.0.0) (2026-05-09)


### ⚠ BREAKING CHANGES

* **transcoder:** existing deployments that relied on implicit software fallback now see hardware failures (/dev/dri permissions, missing QSV runtime, etc.) as job failures. Set base.converter.software-fallback: true to restore the prior behavior.

### Features

* **transcoder:** default software-fallback to false ([a25b9eb](https://github.com/newdave/sma-ng/commit/a25b9eb10cb00ada122edc3b9d62172d0cc2f0f4))


### Documentation

* **brainstorming:** qsv transcoding refactor — phased plan (observability then typed pipeline) ([12cf6c9](https://github.com/newdave/sma-ng/commit/12cf6c9ab4dd1cb8ae2eee0684420335a2c4371b))

## [1.15.1](https://github.com/newdave/sma-ng/compare/sma-ng-v1.15.0...sma-ng-v1.15.1) (2026-05-09)


### Bug Fixes

* **manual:** unlink original when extension changes in no-moveto path ([1f23fb0](https://github.com/newdave/sma-ng/commit/1f23fb0bd860d5427d8aa5a558a78e434b5cc781))

## [1.15.0](https://github.com/newdave/sma-ng/compare/sma-ng-v1.14.2...sma-ng-v1.15.0) (2026-05-09)


### Features

* **transcoder:** add base.converter.software-fallback toggle ([4b10a36](https://github.com/newdave/sma-ng/commit/4b10a36af1605557767dd13177906f59264b5469))

## [1.14.2](https://github.com/newdave/sma-ng/compare/sma-ng-v1.14.1...sma-ng-v1.14.2) (2026-05-09)


### Bug Fixes

* **docker:** auto-reconcile /dev/dri GIDs and drop privileges via setpriv ([df3704d](https://github.com/newdave/sma-ng/commit/df3704d0d9942bfc0792d92def98fe20fb0395ae))

## [1.14.1](https://github.com/newdave/sma-ng/compare/sma-ng-v1.14.0...sma-ng-v1.14.1) (2026-05-09)


### Bug Fixes

* **qsv:** strip -qsv_device on software fallback to surface real errors ([5a6145c](https://github.com/newdave/sma-ng/commit/5a6145c6110dea68b9e00a476b9ed1224bf91416))

## [1.14.0](https://github.com/newdave/sma-ng/compare/sma-ng-v1.13.0...sma-ng-v1.14.0) (2026-05-09)


### Features

* **hdr:** add hdr.max-bitrate override to allow HDR copy on 4K profile ([f48e49e](https://github.com/newdave/sma-ng/commit/f48e49e7245468e42c8234cd1d6e860059a21ab0))


### Bug Fixes

* **docker:** source SMA_DAEMON_DB_URL from daemon.env on non-pg profiles ([6417572](https://github.com/newdave/sma-ng/commit/6417572506b61ecec21648b301799c0989d8fc0e))

## [1.13.0](https://github.com/newdave/sma-ng/compare/sma-ng-v1.12.6...sma-ng-v1.13.0) (2026-05-05)


### Features

* **test:** add coverage gate at 90% global + 70% per-module floor ([e68e3b6](https://github.com/newdave/sma-ng/commit/e68e3b66cf4e474a06d4c0a6cd30afa44f90eb32))

## [1.12.6](https://github.com/newdave/sma-ng/compare/sma-ng-v1.12.5...sma-ng-v1.12.6) (2026-05-05)


### Bug Fixes

* **docker:** set apparmor=unconfined to permit AF_UNIX sockets in nested-docker LXC ([9372367](https://github.com/newdave/sma-ng/commit/937236756498b2375dd1a509b305643502f05296))

## [1.12.5](https://github.com/newdave/sma-ng/compare/sma-ng-v1.12.4...sma-ng-v1.12.5) (2026-05-05)


### Reverts

* **docker:** unpin postgres unix socket from PGDATA ([f960be1](https://github.com/newdave/sma-ng/commit/f960be1cc4cdf28b0a6c6e3f5b587446d0613608))

## [1.12.4](https://github.com/newdave/sma-ng/compare/sma-ng-v1.12.3...sma-ng-v1.12.4) (2026-05-05)


### Bug Fixes

* **docker:** pin postgres unix socket to PGDATA to avoid /var/run perms ([c815392](https://github.com/newdave/sma-ng/commit/c815392b33b8c35752b5f902472fe3f44bde3185))

## [1.12.3](https://github.com/newdave/sma-ng/compare/sma-ng-v1.12.2...sma-ng-v1.12.3) (2026-05-05)


### Bug Fixes

* **deploy:** drop stale SMA containers before profile switch ([80303c6](https://github.com/newdave/sma-ng/commit/80303c6fd0386276f44c58d588983c27635528c2))
* **deploy:** drop stale sma-postgres container during pg lifecycle ops ([3663119](https://github.com/newdave/sma-ng/commit/36631194e0ad8620ceca8cae5f62a6b91930864d))

## [1.12.2](https://github.com/newdave/sma-ng/compare/sma-ng-v1.12.1...sma-ng-v1.12.2) (2026-05-05)


### Bug Fixes

* **deploy:** bring up bundled postgres on -pg profiles + chown daemon.env ([6b78399](https://github.com/newdave/sma-ng/commit/6b78399870418af639939d90be1ce0729ca4ee6c))

## [1.12.1](https://github.com/newdave/sma-ng/compare/sma-ng-v1.12.0...sma-ng-v1.12.1) (2026-05-05)


### Bug Fixes

* **deploy:** create install dirs before stamping daemon.env ([6650ddf](https://github.com/newdave/sma-ng/commit/6650ddf4a8260217023d4e4612f696022153c8a3))

## [1.12.0](https://github.com/newdave/sma-ng/compare/sma-ng-v1.11.1...sma-ng-v1.12.0) (2026-05-05)


### Features

* **deploy:** auto-create remote deploy_dir from deploy:mise ([470562e](https://github.com/newdave/sma-ng/commit/470562e4c400b82f49fb62c4f0522cd3c2793384))

## [1.11.1](https://github.com/newdave/sma-ng/compare/sma-ng-v1.11.0...sma-ng-v1.11.1) (2026-05-02)


### Bug Fixes

* **ffmpeg:** add second-tier full-software retry when QSV pipeline fails ([46dbccf](https://github.com/newdave/sma-ng/commit/46dbccf838b80d03d8ead7bf9be4f66a15ea5b59))

## [1.11.0](https://github.com/newdave/sma-ng/compare/sma-ng-v1.10.6...sma-ng-v1.11.0) (2026-05-02)


### Features

* **deploy:** add deploy:reload mise task for hot-reload after config:roll ([28a5a4b](https://github.com/newdave/sma-ng/commit/28a5a4bf946add15b45d842c7c842e24b77eb37e))

## [1.10.6](https://github.com/newdave/sma-ng/compare/sma-ng-v1.10.5...sma-ng-v1.10.6) (2026-05-02)


### Bug Fixes

* **mediaprocessor:** retry once with software decode when QSV decoder init fails ([e684597](https://github.com/newdave/sma-ng/commit/e684597dd9cb68b90efbdd219585a36230cdc1b8))

## [1.10.5](https://github.com/newdave/sma-ng/compare/sma-ng-v1.10.4...sma-ng-v1.10.5) (2026-05-02)


### Bug Fixes

* **mediaprocessor:** defensive fallback when audio filter zeroes all streams ([e05f238](https://github.com/newdave/sma-ng/commit/e05f238c578261d34f3a5036c4f9f07f11095815))

## [1.10.4](https://github.com/newdave/sma-ng/compare/sma-ng-v1.10.3...sma-ng-v1.10.4) (2026-05-02)


### Bug Fixes

* **schema:** coerce permissions.mode int → octal string ([947839c](https://github.com/newdave/sma-ng/commit/947839c2732e93281e89f6d588b2b131e55dcb86))

## [1.10.3](https://github.com/newdave/sma-ng/compare/sma-ng-v1.10.2...sma-ng-v1.10.3) (2026-05-01)


### Bug Fixes

* **config:** silence Unknown-config-key warnings for stale-on-disk dups + add legacy-alias schema fields ([be54bba](https://github.com/newdave/sma-ng/commit/be54bba7c084b647dc0f6c715b9c7d342a758e50))

## [1.10.2](https://github.com/newdave/sma-ng/compare/sma-ng-v1.10.1...sma-ng-v1.10.2) (2026-05-01)


### Bug Fixes

* **converter:** restore source on tag-step failure; teach auditor about .tag leftovers ([bbc8dc4](https://github.com/newdave/sma-ng/commit/bbc8dc4002de17e196160a083c890d47a928d43b))

## [1.10.1](https://github.com/newdave/sma-ng/compare/sma-ng-v1.10.0...sma-ng-v1.10.1) (2026-05-01)


### Bug Fixes

* **qsv:** move extra-hw-frames from base.converter to base.video + base.hdr ([70f687c](https://github.com/newdave/sma-ng/commit/70f687c1dfbf5c0e75cda3fef7aec9b7c72c8f00))

## [1.10.0](https://github.com/newdave/sma-ng/compare/sma-ng-v1.9.1...sma-ng-v1.10.0) (2026-05-01)


### Features

* **deploy:** expose worker count via setup/local.yml (deploy + per-host) ([8a2dd12](https://github.com/newdave/sma-ng/commit/8a2dd126dabd51a677adfb0a6d293343c095cc2d))

## [1.9.1](https://github.com/newdave/sma-ng/compare/sma-ng-v1.9.0...sma-ng-v1.9.1) (2026-05-01)


### Bug Fixes

* **qsv:** use flat settings.look_ahead_depth, not nonexistent settings.video ([90dc5fb](https://github.com/newdave/sma-ng/commit/90dc5fb885d8b2694d013befa0f99422c8f7d008))

## [1.9.0](https://github.com/newdave/sma-ng/compare/sma-ng-v1.8.2...sma-ng-v1.9.0) (2026-05-01)


### Features

* **qsv:** expose extra-hw-frames as base.converter yaml override ([03fb7b9](https://github.com/newdave/sma-ng/commit/03fb7b9943c2ee17fcd3d6cebf05884b9d75b47b))

## [1.8.2](https://github.com/newdave/sma-ng/compare/sma-ng-v1.8.1...sma-ng-v1.8.2) (2026-05-01)


### Bug Fixes

* **qsv:** size input-scope extra_hw_frames from look_ahead_depth + 4, cap at 100 ([9c01efb](https://github.com/newdave/sma-ng/commit/9c01efb092c47ebec83af5b6e4a869a90a847e90))

## [1.8.1](https://github.com/newdave/sma-ng/compare/sma-ng-v1.8.0...sma-ng-v1.8.1) (2026-05-01)


### Bug Fixes

* **qsv:** drop encoder-scope -extra_hw_frames rejected by ffmpeg 8.x ([a5a1c58](https://github.com/newdave/sma-ng/commit/a5a1c581e593448b5692105b27bd8f145f01cc2a))

## [1.8.0](https://github.com/newdave/sma-ng/compare/sma-ng-v1.7.1...sma-ng-v1.8.0) (2026-05-01)


### Features

* **dashboard:** multi-select bulk requeue/cancel/delete ([16813d9](https://github.com/newdave/sma-ng/commit/16813d9c5e67b9c465c63822c12798521e724de8))
* **dashboard:** surface skipped count in submit toast ([c1f4b7b](https://github.com/newdave/sma-ng/commit/c1f4b7b70834cb66988c33dc222a2abfcab15b40))

## [1.7.1](https://github.com/newdave/sma-ng/compare/sma-ng-v1.7.0...sma-ng-v1.7.1) (2026-05-01)


### Bug Fixes

* **handler:** skip same-extension files at queue time ([b4385de](https://github.com/newdave/sma-ng/commit/b4385de5a84527b78fac7c556bb9925ef9facbcb))

## [1.7.0](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.99...sma-ng-v1.7.0) (2026-05-01)


### Features

* **audit:** add distributed library audit subsystem ([32148b7](https://github.com/newdave/sma-ng/commit/32148b7a9778d37abff6c2a115f0fa0076fc2516))
* **integrations:** direct Emby + Jellyfin library refresh ([416a8eb](https://github.com/newdave/sma-ng/commit/416a8eb5a9697c2bc3ced0477c0f92c5bf4724be))


### Bug Fixes

* **mediaprocessor:** bound stderr-sidecar parent-logger walk ([a407a35](https://github.com/newdave/sma-ng/commit/a407a352a23c42433a39690cf95c892374f9d23e))

## [1.6.99](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.98...sma-ng-v1.6.99) (2026-05-01)


### Bug Fixes

* **types:** resolve all pyright errors and warnings across codebase ([2816ff6](https://github.com/newdave/sma-ng/commit/2816ff6c7b3d8f369f884debeecca888b3733640))


### Documentation

* **errors:** update /errors command for local.yml config format ([57dc702](https://github.com/newdave/sma-ng/commit/57dc7025834bc4f11dd1db6ec9b480d91fc761c7))

## [1.6.98](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.97...sma-ng-v1.6.98) (2026-05-01)


### Features

* **log:** write full ffmpeg stderr to per-job sidecar on failure ([f576cd4](https://github.com/newdave/sma-ng/commit/f576cd466d496d8dad6270779707203dccacfc0b))

## [1.6.97](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.96...sma-ng-v1.6.97) (2026-05-01)


### Bug Fixes

* **ffmpeg:** prefix '0' on all-negation disposition values ([85a62c0](https://github.com/newdave/sma-ng/commit/85a62c075ecd0791adc20eb449e57e8f55b44e8a))

## [1.6.96](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.95...sma-ng-v1.6.96) (2026-04-30)


### Features

* **daemon:** auto-reload sma-ng.yml on file change ([37e2ff9](https://github.com/newdave/sma-ng/commit/37e2ff9cb28fd3f8be925b2f9a176e53105f1251))


### Documentation

* **daemon:** document config auto-reload watcher ([4c697c8](https://github.com/newdave/sma-ng/commit/4c697c8edf5b4719a889cc51f3e8b2f28ae26919))
* **prp:** add config-file-watcher PRP and task breakdown ([72751a1](https://github.com/newdave/sma-ng/commit/72751a15256e738688af724aa6711ebde56765f9))

## [1.6.95](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.94...sma-ng-v1.6.95) (2026-04-30)


### Bug Fixes

* **log:** shell-quote ffmpeg command items containing spaces ([e4743d9](https://github.com/newdave/sma-ng/commit/e4743d9a0fd0c8c57e76a0221bdc337a3e44cb20))

## [1.6.94](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.93...sma-ng-v1.6.94) (2026-04-30)


### Features

* **config:** warn + normalize mov_text/mkv mismatch ([93d67dc](https://github.com/newdave/sma-ng/commit/93d67dc26032812d7784c89257fe9731499c831a))


### Documentation

* tune QSV HEVC ICQ + HDR color tags ([4809afd](https://github.com/newdave/sma-ng/commit/4809afd807acc221f7e553ff82611e91df379625))

## [1.6.93](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.92...sma-ng-v1.6.93) (2026-04-30)


### Features

* **qsv,hdr:** ICQ tuning, preset whitelist, deeper look-ahead, HDR color tags ([333aa02](https://github.com/newdave/sma-ng/commit/333aa0295dd720d5122c94fbdf3a204a2a7cf048))

## [1.6.92](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.91...sma-ng-v1.6.92) (2026-04-30)


### Documentation

* **prp:** add remove-autoprocess-ini-mentions PRP and task breakdown ([620166c](https://github.com/newdave/sma-ng/commit/620166cfb09564cab1779cb5c5af61091f9ef2c1))
* **prp:** add remove-update-py-ini-fallback PRP and task breakdown ([81a5d66](https://github.com/newdave/sma-ng/commit/81a5d66453ea5cf50243cf516abc99ad9ac74174))

## [1.6.91](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.90...sma-ng-v1.6.91) (2026-04-30)


### Documentation

* drop autoProcess.ini references from active docs ([231f1e3](https://github.com/newdave/sma-ng/commit/231f1e31df2575b6c17189868362892cee7e3311))

## [1.6.90](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.89...sma-ng-v1.6.90) (2026-04-29)


### Documentation

* **multi-instance:** drop systemd, cross-link cluster-operations ([f60eff1](https://github.com/newdave/sma-ng/commit/f60eff1196a09db501e23e32780c42cd33f6a2a1))

## [1.6.89](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.88...sma-ng-v1.6.89) (2026-04-29)


### Documentation

* **cluster:** add cluster-operations runbook + cross-links ([f892831](https://github.com/newdave/sma-ng/commit/f892831c7283a3b4f73c793bdd9758fcaed9109b))

## [1.6.88](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.87...sma-ng-v1.6.88) (2026-04-29)


### Features

* **mise:** add cluster:{drain,pause,resume,upgrade} wrappers ([198d0bb](https://github.com/newdave/sma-ng/commit/198d0bb9d01f2b45bb42e55b214282832a00e39f))

## [1.6.87](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.86...sma-ng-v1.6.87) (2026-04-28)


### Features

* **scheduler:** round-robin worker wake-up + chain-wake on burst ([4f407a2](https://github.com/newdave/sma-ng/commit/4f407a23d4ea9105c7f8ec50ea4c0dd61b2011dc))

## [1.6.86](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.85...sma-ng-v1.6.86) (2026-04-28)


### Features

* **logging:** use final output filename in 'Job completed' log lines ([606cba8](https://github.com/newdave/sma-ng/commit/606cba87adcb9fb20c64a86aa08a4d269c04ab80))

## [1.6.85](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.84...sma-ng-v1.6.85) (2026-04-27)


### Features

* **autoscan:** fan-out autoscan refs to every routing rule on roll ([eb4311e](https://github.com/newdave/sma-ng/commit/eb4311e5eadd5beb43afab91b7f6058cb59fc77b))

## [1.6.84](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.83...sma-ng-v1.6.84) (2026-04-27)


### Features

* **autoscan:** trigger Cloudbox Autoscan webhook after conversion ([bd8e3f2](https://github.com/newdave/sma-ng/commit/bd8e3f2ccb126251964d8d41da07776dcb2616f5))

## [1.6.83](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.82...sma-ng-v1.6.83) (2026-04-27)


### Bug Fixes

* **cluster:** reflect drain/pause/resume/restart/shutdown in node status ([b3dab2f](https://github.com/newdave/sma-ng/commit/b3dab2f65dd69313e9558456d85c40eb6affe784))

## [1.6.82](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.81...sma-ng-v1.6.82) (2026-04-27)


### Bug Fixes

* **arr:** chain DownloadedScan after Rescan so converted file is imported ([fdb9fd6](https://github.com/newdave/sma-ng/commit/fdb9fd6f2b695c1cdc6350f8b9b835c8f528a0c4))

## [1.6.81](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.80...sma-ng-v1.6.81) (2026-04-27)


### Bug Fixes

* **naming:** re-probe converted output so rename reflects encoded codec ([0d82173](https://github.com/newdave/sma-ng/commit/0d82173c0b6e1553c83d9f1e7a363ec120f9ace4))

## [1.6.80](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.79...sma-ng-v1.6.80) (2026-04-26)


### Bug Fixes

* **admin:** rename Alpine confirm() method to avoid shadowing window.confirm ([0518697](https://github.com/newdave/sma-ng/commit/0518697c7ecb9c0121cab50b34d556b78bc87c7e))
* **ui:** apply tailwind darkMode config after CDN script loads ([00a0b78](https://github.com/newdave/sma-ng/commit/00a0b78007e9bd1095bb319b9ef1f21ef2119859))
* **ui:** comprehensive light/dark mode compatibility fixes ([69d5352](https://github.com/newdave/sma-ng/commit/69d5352d3da01e6ec8569d6654d8ba1abacbfdae))

## [1.6.79](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.78...sma-ng-v1.6.79) (2026-04-26)


### Bug Fixes

* **ui:** define toggleTheme() in dashboard and admin pages ([02de316](https://github.com/newdave/sma-ng/commit/02de316d987b6d0e89720544ed766e35db5de79b))

## [1.6.78](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.77...sma-ng-v1.6.78) (2026-04-26)


### Bug Fixes

* **deploy:** pass use_sudo flag instead of prefix string in ensure_remote_node_name ([7f63332](https://github.com/newdave/sma-ng/commit/7f63332ebd71d7c50c9ed9ef0b70db17d895b40f))

## [1.6.77](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.76...sma-ng-v1.6.77) (2026-04-26)


### Bug Fixes

* **deploy:** stamp SMA_NODE_NAME into daemon.env during deploy:docker ([9641bac](https://github.com/newdave/sma-ng/commit/9641bac42d9b2ddeec0a8038c6d015e3dc97b8e7))

## [1.6.76](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.75...sma-ng-v1.6.76) (2026-04-26)


### Features

* **lint:** pre-commit rule enforcing logging conventions ([7f30d14](https://github.com/newdave/sma-ng/commit/7f30d147c2d2b97be622558de67fd68b424276ef))

## [1.6.75](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.74...sma-ng-v1.6.75) (2026-04-26)


### Bug Fixes

* **log:** drop multi-line offenders the formatter can't reach ([bd30db7](https://github.com/newdave/sma-ng/commit/bd30db700ec8abb49df231d7a207f1fdb0ad8c5f))

## [1.6.74](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.73...sma-ng-v1.6.74) (2026-04-26)


### Features

* **log:** SingleLineFormatter + RedactingFilter ([1838bbc](https://github.com/newdave/sma-ng/commit/1838bbccae41097385af09306e38ba3c1b140377))


### Documentation

* **brainstorm:** logging refactor session notes ([45c6ad4](https://github.com/newdave/sma-ng/commit/45c6ad484d31266eda00026f3bfdc92f22fbf9d5))

## [1.6.73](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.72...sma-ng-v1.6.73) (2026-04-26)


### Bug Fixes

* **yaml:** return plain types from yamlconfig.load so safe_dump works ([ad18ded](https://github.com/newdave/sma-ng/commit/ad18ded127b77c99b6e98852959496cd0e6c6850))

## [1.6.72](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.71...sma-ng-v1.6.72) (2026-04-26)


### Bug Fixes

* **daemon:** SMA_NODE_NAME wins over generated UUID for node identity ([569d463](https://github.com/newdave/sma-ng/commit/569d4636665af8a20c64e40b5df6161742256d40))

## [1.6.71](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.70...sma-ng-v1.6.71) (2026-04-26)


### Bug Fixes

* **plex:** refresh library independently of post-process scripts ([523196a](https://github.com/newdave/sma-ng/commit/523196aab7ecd951b60026c78593b8be37ce85c5))

## [1.6.70](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.69...sma-ng-v1.6.70) (2026-04-26)


### Bug Fixes

* **arr:** rescan converted files via RescanSeries/RescanMovie ([d1c39d7](https://github.com/newdave/sma-ng/commit/d1c39d723cb575bd72416d1460092082640f69e9))


### Documentation

* drop SQLite references and INI-era config examples ([d169810](https://github.com/newdave/sma-ng/commit/d169810eb7ebb55ad110b5fb4ab2499582fedf49))

## [1.6.69](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.68...sma-ng-v1.6.69) (2026-04-26)


### Features

* **config:** drop .mp4 from default media-extensions ([856625b](https://github.com/newdave/sma-ng/commit/856625baa0fcfa96724184a8503e6d7d13edfae1))

## [1.6.68](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.67...sma-ng-v1.6.68) (2026-04-26)


### Bug Fixes

* **webhook:** drop setup/local.yml from api-key fallback chain ([1530fc4](https://github.com/newdave/sma-ng/commit/1530fc4cf594353c22784ddae8fcb91f0321938e))

## [1.6.67](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.66...sma-ng-v1.6.67) (2026-04-26)


### Bug Fixes

* **webhook:** resolve api key from the same source the daemon uses ([e7dd8fe](https://github.com/newdave/sma-ng/commit/e7dd8fed4ac55672d6ed216bf9a88ddc0086d323))

## [1.6.66](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.65...sma-ng-v1.6.66) (2026-04-26)


### Features

* **yaml:** dedup-aware loader merges duplicate top-level keys ([ef0d33c](https://github.com/newdave/sma-ng/commit/ef0d33cb8b175f9167c497191294f82efc771d2b))


### Bug Fixes

* **deploy:** route every sma-ng.yml writer through the dedup-aware loader ([e40bb0e](https://github.com/newdave/sma-ng/commit/e40bb0e65a15a8e46bb427ad48ca43ff56a12bd5))

## [1.6.65](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.64...sma-ng-v1.6.65) (2026-04-26)


### Bug Fixes

* **scripts:** tolerate duplicate keys in local-config YAML loader ([33e1191](https://github.com/newdave/sma-ng/commit/33e11917d2264def5e71297cbcfd70091b85ad66))
* **webhook:** use venv python and surface api_key resolution errors ([e3ad54f](https://github.com/newdave/sma-ng/commit/e3ad54fe4af714f080d652b28d165a0eb4a24dc9))

## [1.6.64](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.63...sma-ng-v1.6.64) (2026-04-26)


### Bug Fixes

* **ci:** exclude auto-generated CHANGELOG.md from markdownlint ([d70de92](https://github.com/newdave/sma-ng/commit/d70de92f2bb0b78cac97e66c9a29de09a0515dfd))

## [1.6.63](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.62...sma-ng-v1.6.63) (2026-04-26)


### Bug Fixes

* **docker:** pin container hostname so node identity survives recreate ([6a64fe3](https://github.com/newdave/sma-ng/commit/6a64fe365cae9bf6c8b61e40d662f0ac25b09f2e))

## [1.6.62](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.61...sma-ng-v1.6.62) (2026-04-26)


### Bug Fixes

* **release:** add build to dev deps so build:dist task works ([a7e89e7](https://github.com/newdave/sma-ng/commit/a7e89e759d47762a150d9c1d9fc2d5b11ea39973))
* **tests:** use sys.executable in local-config subprocess invocations ([acd6437](https://github.com/newdave/sma-ng/commit/acd6437b2c3b23dd53b986e5540fb6d5b2d1e6d4))

## [1.6.61](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.60...sma-ng-v1.6.61) (2026-04-26)


### Features

* **daemon:** prefer idle peer nodes when claiming pending jobs ([0c902d7](https://github.com/newdave/sma-ng/commit/0c902d7fec93ef13ad3443cb3a98b75f110358cd))


### Bug Fixes

* **dashboard:** rebuild Config Mappings panel for routing rules ([1bf6aec](https://github.com/newdave/sma-ng/commit/1bf6aec801e5f3ea7f549c30f884536d01e570d0))

## [1.6.60](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.59...sma-ng-v1.6.60) (2026-04-26)


### Bug Fixes

* **deploy:** chown transferred files to the SSH user when use_sudo=true ([04deaaf](https://github.com/newdave/sma-ng/commit/04deaaf332e26cead775123ed5a8deafe3a0154d))

## [1.6.59](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.58...sma-ng-v1.6.59) (2026-04-26)


### Bug Fixes

* **deploy:** config:roll auto-installs ruamel.yaml on remote hosts ([5752392](https://github.com/newdave/sma-ng/commit/5752392bb55ab671f32df690816db297c742d6ea))

## [1.6.58](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.57...sma-ng-v1.6.58) (2026-04-26)


### Bug Fixes

* **deploy:** config:roll uses venv python3 locally and remotely ([448bce5](https://github.com/newdave/sma-ng/commit/448bce5fee5ae278263a48b168457bfe8f38568b))

## [1.6.57](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.56...sma-ng-v1.6.57) (2026-04-26)


### Features

* **deploy:** stamp .local.yml profiles: overrides into sma-ng.yml ([a065c97](https://github.com/newdave/sma-ng/commit/a065c971fe2ed14bdd4bb5c3966ba6318fb89d38))

## [1.6.56](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.55...sma-ng-v1.6.56) (2026-04-26)


### Features

* **deploy:** stamp .local.yml base: overrides into sma-ng.yml ([38afc94](https://github.com/newdave/sma-ng/commit/38afc9473ce5c0aeacf3916816dbd7aa0e747f7e))

## [1.6.55](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.54...sma-ng-v1.6.55) (2026-04-26)


### Documentation

* **deployment:** drop deploy:exec references ([81b9315](https://github.com/newdave/sma-ng/commit/81b93150cba147292b35372d5a4d2fcee2e67dc6))

## [1.6.54](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.53...sma-ng-v1.6.54) (2026-04-26)


### Documentation

* **deploy:** refresh .local.yml.sample for four-bucket sma-ng.yml ([cff58e9](https://github.com/newdave/sma-ng/commit/cff58e9d3c90d47f4eb1a4f1f4578f25a93167f5))

## [1.6.53](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.52...sma-ng-v1.6.53) (2026-04-26)


### Bug Fixes

* **docker:** patch ffmpeg/ffprobe at 4-space indent for four-bucket yaml ([9069294](https://github.com/newdave/sma-ng/commit/90692940f8694a807ad260085e492a15a344e6a4))

## [1.6.52](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.51...sma-ng-v1.6.52) (2026-04-26)


### Documentation

* restructure configuration + daemon reference for four-bucket sma-ng.yml ([b1a3d5d](https://github.com/newdave/sma-ng/commit/b1a3d5d967e27abd5d010511520ab23eeac909a2))

## [1.6.51](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.50...sma-ng-v1.6.51) (2026-04-26)


### Features

* **config:** schema-driven sma-ng.yml.sample generator ([50b5f4d](https://github.com/newdave/sma-ng/commit/50b5f4de460c834a9a871cd3f7037dc0a5b0e1a2))

## [1.6.50](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.49...sma-ng-v1.6.50) (2026-04-26)

### Features

* **config:** add ConfigLoader with longest-prefix routing engine ([83aa49c](https://github.com/newdave/sma-ng/commit/83aa49c4d6d1d69f3cd71b68229c8a1a20f9f5f1))

## [1.6.49](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.48...sma-ng-v1.6.49) (2026-04-26)

### Features

* **config:** add pydantic v2 schema for sma-ng.yml restructure ([68b76b8](https://github.com/newdave/sma-ng/commit/68b76b87a6c05a97c982c4fcce8133e1181fa22b))
* **metrics:** add /api/metrics endpoint and cluster metrics dashboard ([1f99fd7](https://github.com/newdave/sma-ng/commit/1f99fd7d97e91967a121d8a9d590e73ca4b23b48))
* **metrics:** record input file sizes at job completion ([943a1f1](https://github.com/newdave/sma-ng/commit/943a1f150736195f34a0a4575b63444b1942f23d))

## [1.6.48](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.47...sma-ng-v1.6.48) (2026-04-25)

### Features

* **ui:** add light/dark theme toggle to web UI ([9b2ea54](https://github.com/newdave/sma-ng/commit/9b2ea546d11ee58705affbf20ed3558570addd51))

## [1.6.47](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.46...sma-ng-v1.6.47) (2026-04-25)

### Features

* **cluster:** display node name from SMA_NODE_NAME instead of UUID in admin UI ([b26896e](https://github.com/newdave/sma-ng/commit/b26896e1b5f52d629c86b47c94253a7c03bb278b))

## [1.6.46](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.45...sma-ng-v1.6.46) (2026-04-25)

### Documentation

* correct .local.yml.sample host labels and mark address/user as required ([1678c6f](https://github.com/newdave/sma-ng/commit/1678c6feeded56526edd3f67c5eb0bb4b97bc193))

## [1.6.45](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.44...sma-ng-v1.6.45) (2026-04-25)

### Bug Fixes

* **deploy:** use $ssh_target in deploy:mise rsync instead of bare $host ([bfe2dda](https://github.com/newdave/sma-ng/commit/bfe2dda014464e66435df363f5def27af9d0c3d1))

## [1.6.44](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.43...sma-ng-v1.6.44) (2026-04-25)

### Bug Fixes

* **deploy:** use hosts key in deploy:check to match named-host .local.yml schema ([d47700b](https://github.com/newdave/sma-ng/commit/d47700b00486778019e3788e83a58471fd2b532e))

## [1.6.43](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.42...sma-ng-v1.6.43) (2026-04-25)

### Bug Fixes

* **deploy:** add lc() helper to lib.sh and fix broken \"\$CFG\" quoting across all mise tasks ([037ec68](https://github.com/newdave/sma-ng/commit/037ec6880ec383785887b0dcc9007748a8e6e63a))

### Documentation

* sync .local.yml.sample with named-host schema ([bbe2bcf](https://github.com/newdave/sma-ng/commit/bbe2bcfe8335a5c8e111f7be754a5aa4ded6e82b))

## [1.6.42](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.41...sma-ng-v1.6.42) (2026-04-25)

### Features

* **cluster:** add node_expiry_days and log_archive_* settings to sma-ng.yml.sample ([2b4b352](https://github.com/newdave/sma-ng/commit/2b4b352e596fb449f4e715ee4052284eb99416da))
* **cluster:** admin API endpoints for cluster config ([266c673](https://github.com/newdave/sma-ng/commit/266c6732ac154b05445249605663ed786a6b704e))
* **cluster:** admin UI — cluster config editor and push-from-node button ([25ad5ab](https://github.com/newdave/sma-ng/commit/25ad5ab0ef28736d7a74968c20af038c79183134))
* **cluster:** DB config merge in PathConfigManager.load_config ([c51f3c1](https://github.com/newdave/sma-ng/commit/c51f3c19add04c8e3e3c7feaaaba3a74e790a3e2))
* **cluster:** heartbeat loop — node expiry and log archival triggers ([3e2314a](https://github.com/newdave/sma-ng/commit/3e2314a419475144209b5527228574c22f350437))
* **cluster:** Phase 2 — cluster_config table, node expiry, log archival DB methods ([ee408c9](https://github.com/newdave/sma-ng/commit/ee408c98c48eac472ecabfe0a2e8d129a3231d61))

## [1.6.41](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.40...sma-ng-v1.6.41) (2026-04-25)

### Bug Fixes

* remove .mp4 from sma-ng.yml.sample default media_extensions ([8b153ba](https://github.com/newdave/sma-ng/commit/8b153ba7aacefe32ee99a9d25f081cb8c3684e56))

## [1.6.40](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.39...sma-ng-v1.6.40) (2026-04-25)

### Documentation

* add cluster mode section to daemon.md ([5e05c14](https://github.com/newdave/sma-ng/commit/5e05c14b6ac92c9be8b2d2a0d2ca8ebb43de7abe))
* update .local.ini references to .local.yml ([122b9f7](https://github.com/newdave/sma-ng/commit/122b9f71b6d0ff28d6fc21088f12386add5b30b4))

## [1.6.39](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.38...sma-ng-v1.6.39) (2026-04-25)

### Features

* **admin-ui:** add drain/pause/resume buttons and cluster log viewer ([6623898](https://github.com/newdave/sma-ng/commit/662389889f8916fd1cd299bef1ef07d2d23472e7))

## [1.6.38](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.37...sma-ng-v1.6.38) (2026-04-25)

### Features

* **cluster:** add drain/pause/resume node actions and GET /cluster/logs endpoint ([aed0b30](https://github.com/newdave/sma-ng/commit/aed0b300c3020ebb3eea254cb56355e489c517f1))

## [1.6.37](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.36...sma-ng-v1.6.37) (2026-04-25)

### Features

* extend HeartbeatThread for cluster command polling and metrics (T-005) ([b9b95f6](https://github.com/newdave/sma-ng/commit/b9b95f63146fb3907d05df0fd5b16cc2b178a534))

## [1.6.36](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.35...sma-ng-v1.6.36) (2026-04-25)

### Features

* add node_id and log_ttl_days to daemon sample config (T-010) ([20e12b7](https://github.com/newdave/sma-ng/commit/20e12b7a9c60d7e6defbf4c777e4c01623048bf2))
* wire PostgreSQLLogHandler into DAEMON logger when distributed (T-008) ([9a8a366](https://github.com/newdave/sma-ng/commit/9a8a366b76f97c7b09a1140be8c44843fe219887))

## [1.6.35](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.34...sma-ng-v1.6.35) (2026-04-25)

### Features

* add WorkerPool drain/pause modes and hwaccel detection for cluster mode ([3f3088e](https://github.com/newdave/sma-ng/commit/3f3088e9de6d8bcf2153117ebc2a0541b6aa3962))

## [1.6.34](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.33...sma-ng-v1.6.34) (2026-04-25)

### Features

* add node identity cache to constants.py for cluster mode ([e957f15](https://github.com/newdave/sma-ng/commit/e957f15b968ffe51816ccaff6769fd35cd8a9a1e))
* add node_commands and logs tables; extend heartbeat() for cluster mode (T-001) ([4ea57fb](https://github.com/newdave/sma-ng/commit/4ea57fbccccf019de0f18b6b26b4d9303184307c))
* UUID persistence and node identity wiring in config.py ([97c8509](https://github.com/newdave/sma-ng/commit/97c8509dd4ee8fe465b0221cd673659f2c758ff9))

## [1.6.33](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.32...sma-ng-v1.6.33) (2026-04-25)

### Features

* add prepare_models.py to export EfficientNet-B0 to OpenVINO IR ([9b04f1c](https://github.com/newdave/sma-ng/commit/9b04f1cc569cc0dcda88631a3e56e2cda3e3d1e5))
* implement OpenVINO analyzer with frame extraction and heuristic signals ([98019a5](https://github.com/newdave/sma-ng/commit/98019a55bc4edbdaad1cf687b4067f09ca0f1703))

## [1.6.32](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.31...sma-ng-v1.6.32) (2026-04-24)

### Features

* add sma-ng.yml.sample and update deploy tooling for YAML config ([5b8d3d5](https://github.com/newdave/sma-ng/commit/5b8d3d5bdeb14e2774538065cf3d037254efdb67))
* migrate daemon to YAML config with Daemon section and profile support ([b6a480d](https://github.com/newdave/sma-ng/commit/b6a480ddc5c513e4455bfbb4a57e5f49735271fe))
* replace SMAConfigParser with YAML in ReadSettings ([a800244](https://github.com/newdave/sma-ng/commit/a800244e3a64820b4b1647262f16cb9be7918aa9))
* update config audit and roll tasks for YAML format ([5d8f0a5](https://github.com/newdave/sma-ng/commit/5d8f0a562fce5dd0a16fff00323286ab0ceea8d7))
* update Docker for YAML config ([679d1cc](https://github.com/newdave/sma-ng/commit/679d1cc7072f7a16680a76ef4062e5b87d319f05))
* update update.py to support YAML config format ([26cadb3](https://github.com/newdave/sma-ng/commit/26cadb3885712499bc8856014e55f6fbe3830f74))

### Documentation

* update all documentation for YAML config migration ([d948c84](https://github.com/newdave/sma-ng/commit/d948c84ccd93e9dc2779d289fd93e12a5d8f69ab))

## [1.6.31](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.30...sma-ng-v1.6.31) (2026-04-24)

### Features

* add ruamel.yaml dependency for YAML config support ([d7250ac](https://github.com/newdave/sma-ng/commit/d7250acf959ff07784e56e8966e28a8d1bd5f400))

## [1.6.30](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.29...sma-ng-v1.6.30) (2026-04-24)

### Bug Fixes

* preserve Sonarr/Radarr sections when ini_merge --deprecate is run ([50ad738](https://github.com/newdave/sma-ng/commit/50ad7381502d33a1609f84a5fd182571b5f4c953))

## [1.6.29](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.28...sma-ng-v1.6.29) (2026-04-24)

### Bug Fixes

* suppress false deprecation warnings for Sonarr/Radarr sections in ini_audit ([f755d16](https://github.com/newdave/sma-ng/commit/f755d16044265d9eba783b95836d0622f3ed78b5))

## [1.6.28](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.27...sma-ng-v1.6.28) (2026-04-24)

### Features

* add admin node approval and management controls ([b2b640d](https://github.com/newdave/sma-ng/commit/b2b640da1fad78d8fd76c8db6e5b4a2e88e99e3a))

## [1.6.27](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.26...sma-ng-v1.6.27) (2026-04-24)

### Bug Fixes

* make cluster mise tasks executable for discovery ([411b0b3](https://github.com/newdave/sma-ng/commit/411b0b3f935f056b455505c099f94ce44503f1a7))

## [1.6.26](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.25...sma-ng-v1.6.26) (2026-04-23)

### Features

* add cluster lifecycle tasks (start/stop/restart/status) ([d51d9a3](https://github.com/newdave/sma-ng/commit/d51d9a3d78f9dea453625a5275e5037e0e37bccd))
* clean up cluster node on graceful shutdown ([b090079](https://github.com/newdave/sma-ng/commit/b0900797c0d8e6d1cb55d98aedcc977c3293b084))

### Documentation

* document cluster lifecycle tasks and node cleanup ([d5719e6](https://github.com/newdave/sma-ng/commit/d5719e66d61dec3f227f9ab5727c251ab3ef4f38))

## [1.6.25](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.24...sma-ng-v1.6.25) (2026-04-23)

### Bug Fixes

* support shared and suffixed arr config sections ([93018a9](https://github.com/newdave/sma-ng/commit/93018a9e757ee49f7528afcb7fe51749463aca31))

## [1.6.24](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.23...sma-ng-v1.6.24) (2026-04-23)

### Bug Fixes

* stamp service-specific arr config overrides ([9da3d0c](https://github.com/newdave/sma-ng/commit/9da3d0c32f153787130febb8f59b013cb35a6cff))

## [1.6.23](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.22...sma-ng-v1.6.23) (2026-04-23)

### Bug Fixes

* restore custom hook and deploy task tests ([bf795e1](https://github.com/newdave/sma-ng/commit/bf795e17f763a3b725e708b59821b6914098c4ea))

## [1.6.22](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.21...sma-ng-v1.6.22) (2026-04-23)

### Bug Fixes

* vendor repo ini_merge implementation ([3ab9fbe](https://github.com/newdave/sma-ng/commit/3ab9fbeac63c4823c118ae75b60d209d3ac04389))

## [1.6.21](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.20...sma-ng-v1.6.21) (2026-04-23)

### Bug Fixes

* restore ini_merge repo import ([36c8d09](https://github.com/newdave/sma-ng/commit/36c8d094d536a6aaa9718b230c96cbf6a5f662d4))
* use local time in daemon timestamps ([b1425f3](https://github.com/newdave/sma-ng/commit/b1425f31747a8da8f85341042d8116c126173694))

## [1.6.20](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.19...sma-ng-v1.6.20) (2026-04-23)

### Features

* **tasks:** add build:dist task and xml coverage output to test:cov ([f7bd788](https://github.com/newdave/sma-ng/commit/f7bd7881955290d893dc4d52dd3dd5c9627df0fa))

## [1.6.19](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.18...sma-ng-v1.6.19) (2026-04-23)

### Bug Fixes

* code-base tooling config update ([5b7d7bb](https://github.com/newdave/sma-ng/commit/5b7d7bbb4b26939638922c47754f9c6422789c7c))

## [1.6.18](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.17...sma-ng-v1.6.18) (2026-04-23)

### Features

* add bitrate, stream action annotations, forced flag, and filename to output data; update dashboard ([a2d6926](https://github.com/newdave/sma-ng/commit/a2d69266b376486d29bb06bb303cf5ba6ca43a3b))

### Documentation

* add mise installation instructions, full task reference, and examples ([360bb77](https://github.com/newdave/sma-ng/commit/360bb77055c1ea0009166236c8f121958883303d))

## [1.6.17](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.16...sma-ng-v1.6.17) (2026-04-23)

### Features

* switch docs web UI renderer to mistune with mermaid diagram support ([b08899f](https://github.com/newdave/sma-ng/commit/b08899f6f9b6a2f20c8a06cc0eee09a560753dc4))

### Documentation

* add mermaid diagrams for architecture, pipeline, job lifecycle, integrations, and migration flow ([cd564a1](https://github.com/newdave/sma-ng/commit/cd564a1586d3893b3c42f3dace21bef4c191a87c))

## [1.6.16](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.15...sma-ng-v1.6.16) (2026-04-23)

### Documentation

* add migration guide from sickbeard_mp4_automator ([f2340fc](https://github.com/newdave/sma-ng/commit/f2340fc5545af9528e09bf30eda5a0398d03eb69))

## [1.6.15](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.14...sma-ng-v1.6.15) (2026-04-23)

### Bug Fixes

* set default RENDER_GID to 992 for render group ([6e3d192](https://github.com/newdave/sma-ng/commit/6e3d192b605f800d402029782de6ec987d174117))

## [1.6.14](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.13...sma-ng-v1.6.14) (2026-04-23)

### Features

* add deploy:config-audit task and ini_audit helper ([f6ff54f](https://github.com/newdave/sma-ng/commit/f6ff54f1300179440cf8f5580c2bd877be994af5))

### Bug Fixes

* normalize wildcard cluster hostnames in /status response; add directory webhook test ([d55399f](https://github.com/newdave/sma-ng/commit/d55399fdc2cf22d880812073562076b686f4592b))
* restore corrupted deploy task files and add ShellCheck suppressions ([70b03e9](https://github.com/newdave/sma-ng/commit/70b03e9a6265d26effa28cb070b244a94ca2a260))

### Documentation

* add ShellCheck and Markdown linting rules to AGENTS.md and CLAUDE.md ([2ca1456](https://github.com/newdave/sma-ng/commit/2ca1456162408ad3d473dce2fcddf29b7c57bd22))

## [1.6.13](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.12...sma-ng-v1.6.13) (2026-04-22)

### Bug Fixes

* derive docker cluster hostnames from host ([4689e33](https://github.com/newdave/sma-ng/commit/4689e333d8a4ca178ea9b71bc3c9d1a5c313d4ce))

## [1.6.12](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.11...sma-ng-v1.6.12) (2026-04-22)

### Bug Fixes

* rewrite docker shebangs for container venv ([9a3b646](https://github.com/newdave/sma-ng/commit/9a3b6462a7d9730743ebf95892f3ed0b5401778a))

## [1.6.11](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.10...sma-ng-v1.6.11) (2026-04-22)

### Bug Fixes

* use shared ssh helper in deploy docker-upgrade health check ([f69d6f3](https://github.com/newdave/sma-ng/commit/f69d6f3fe24f5404b8ed2d6e01e8486b54272041))

## [1.6.10](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.9...sma-ng-v1.6.10) (2026-04-22)

### Features

* add docker deploy tasks for bundled postgres management ([32d80f6](https://github.com/newdave/sma-ng/commit/32d80f6b0398772711924d7e4248879792757847))

### Bug Fixes

* docker stuff ([286252e](https://github.com/newdave/sma-ng/commit/286252e2504e904db92d6c73839b09e78120ca48))

## [1.6.9](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.8...sma-ng-v1.6.9) (2026-04-22)

### Features

* add analyzer config and openvino backend scaffold ([c7624c9](https://github.com/newdave/sma-ng/commit/c7624c92d395409c8cd9ece2b6c3b581db7de435))
* apply analyzer recommendations in media planning ([6bac61a](https://github.com/newdave/sma-ng/commit/6bac61ad19c6585030b521d8c1a727a8b2c84963))

## [1.6.8](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.7...sma-ng-v1.6.8) (2026-04-22)

### Bug Fixes

* refresh docker runtime configuration ([10f4669](https://github.com/newdave/sma-ng/commit/10f466997b99c22cacc6a6a0231c57a6cee22b47))

## [1.6.7](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.6...sma-ng-v1.6.7) (2026-04-22)

### Bug Fixes

* honor rewritten paths for config routing ([88de91b](https://github.com/newdave/sma-ng/commit/88de91b4247d9cb956a391cfface7971246fa050))
* improve daemon status handling under load ([70c92e5](https://github.com/newdave/sma-ng/commit/70c92e586b9d23d21a988dcffacb7af6792eac3f))

### Documentation

* clarify logical commit grouping rules ([07bda0a](https://github.com/newdave/sma-ng/commit/07bda0a8d867a7152332682bdfc6905b4d69f042))

## [1.6.6](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.5...sma-ng-v1.6.6) (2026-04-22)

### Bug Fixes

* expose full DRI topology for Intel SR-IOV guests ([3755897](https://github.com/newdave/sma-ng/commit/3755897fb348620b19770a1cea61e862790e5c1b))

### Documentation

* document Intel SR-IOV docker requirements ([2ad65d4](https://github.com/newdave/sma-ng/commit/2ad65d47bad36f3099fd12f3fc7736bc115c3c62))

## [1.6.5](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.4...sma-ng-v1.6.5) (2026-04-22)

### Bug Fixes

* align docker compose env handling ([1f0167a](https://github.com/newdave/sma-ng/commit/1f0167a253447bd471df756bbb63dbd541b9c9e2))

### Documentation

* add Codex /errors command mirror ([e239184](https://github.com/newdave/sma-ng/commit/e239184f6bf63500364445bdbe9ec02c1bed3750))
* update docker compose quickstart env setup ([9fe5c3e](https://github.com/newdave/sma-ng/commit/9fe5c3ed15beb155e31735e5dac9a310fa68484d))

## [1.6.4](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.3...sma-ng-v1.6.4) (2026-04-22)

### Bug Fixes

* defer path rewrites to job-creation time in handler ([f681f03](https://github.com/newdave/sma-ng/commit/f681f031d4d81dc2c3f995549c86375ee3353639))
* require SMA_DAEMON_DB_URL for non-pg profiles via :? syntax ([2390cb5](https://github.com/newdave/sma-ng/commit/2390cb52b26e64803ded599a3d80b006a3f3a297))

## [1.6.3](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.2...sma-ng-v1.6.3) (2026-04-22)

### Bug Fixes

* wire sma-pgsql internal hostname for -pg compose profiles ([d32e845](https://github.com/newdave/sma-ng/commit/d32e845c3b36460bf5150f7dfdeaafeb9249df30))

## [1.6.2](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.1...sma-ng-v1.6.2) (2026-04-22)

### Bug Fixes

* remove :? from POSTGRES_PASSWORD fallback in docker-compose.yml ([58a8a55](https://github.com/newdave/sma-ng/commit/58a8a55b252dbbcdf4b540da010408ece4d4b932))

## [1.6.1](https://github.com/newdave/sma-ng/compare/sma-ng-v1.6.0...sma-ng-v1.6.1) (2026-04-22)

### Bug Fixes

* _append_env returns 0 when value is empty under set -e ([c8bcac4](https://github.com/newdave/sma-ng/commit/c8bcac4550047dbfe126718f5fbf2f7f2d76345b))

## [1.6.0](https://github.com/newdave/sma-ng/compare/sma-ng-v1.5.2...sma-ng-v1.6.0) (2026-04-22)

### Features

* add SMA_DAEMON_DB_* component env vars for PostgreSQL connection ([a585f2d](https://github.com/newdave/sma-ng/commit/a585f2da331069c301e701e4c50721ad1ea38cbb))

## [1.5.2](https://github.com/newdave/sma-ng/compare/sma-ng-v1.5.1...sma-ng-v1.5.2) (2026-04-22)

### Bug Fixes

* stop overriding SMA_DAEMON_DB_URL in *-pg compose services and docker-upgrade ([97b353c](https://github.com/newdave/sma-ng/commit/97b353c11b041bad6edb6e6a3028eee7d74564bb))

## [1.5.1](https://github.com/newdave/sma-ng/compare/sma-ng-v1.5.0...sma-ng-v1.5.1) (2026-04-22)

### Bug Fixes

* apply path_rewrites inside get_config_for_path and get_args_for_path ([d1a34a6](https://github.com/newdave/sma-ng/commit/d1a34a6aafa527cc84b64b48ca46fa040835d71e))

## [1.5.0](https://github.com/newdave/sma-ng/compare/sma-ng-v1.4.3...sma-ng-v1.5.0) (2026-04-22)

### Features

* add deploy:ghcr-login mise task for GHCR image access ([e2671cb](https://github.com/newdave/sma-ng/commit/e2671cb9608041e5e44e54412b0d6018d793bb33))

## [1.4.3](https://github.com/newdave/sma-ng/compare/sma-ng-v1.4.2...sma-ng-v1.4.3) (2026-04-22)

### Bug Fixes

* construct and inject SMA_DAEMON_DB_URL from PG vars in deploy:docker-upgrade ([c3e86d5](https://github.com/newdave/sma-ng/commit/c3e86d51ca75d9ec5bb73f4df10e1ece5b3a92f4))

## [1.4.2](https://github.com/newdave/sma-ng/compare/sma-ng-v1.4.1...sma-ng-v1.4.2) (2026-04-22)

### Bug Fixes

* remove :? validation from non-pg SMA_DAEMON_DB_URL in docker-compose.yml ([4c0867c](https://github.com/newdave/sma-ng/commit/4c0867c351c0bd554cb74194f75e5211e49e0152))

## [1.4.1](https://github.com/newdave/sma-ng/compare/sma-ng-v1.4.0...sma-ng-v1.4.1) (2026-04-22)

### Bug Fixes

* inject POSTGRES_PASSWORD into docker compose commands in deploy:docker-upgrade ([acf6e83](https://github.com/newdave/sma-ng/commit/acf6e83b034229f3336fd6dc665da2b6b6726836))

## [1.4.0](https://github.com/newdave/sma-ng/compare/sma-ng-v1.3.5...sma-ng-v1.4.0) (2026-04-22)

### Features

* add deploy:docker-upgrade mise task for Docker Compose installations ([881cca7](https://github.com/newdave/sma-ng/commit/881cca7da26a5989e460833bdf0e9aa1e18f25ef))

## [1.3.5](https://github.com/newdave/sma-ng/compare/sma-ng-v1.3.4...sma-ng-v1.3.5) (2026-04-21)

### Bug Fixes

* update intel QSV/VAAPI render group GID to 109 ([e1a4321](https://github.com/newdave/sma-ng/commit/e1a43212cf7651d69feeed339eba3e5ce800c264))

## [1.3.4](https://github.com/newdave/sma-ng/compare/sma-ng-v1.3.3...sma-ng-v1.3.4) (2026-04-21)

### Documentation

* fix SMA_CONFIG path and document RENDER_GID in daemon.env.sample ([9004728](https://github.com/newdave/sma-ng/commit/90047282660a1c85aabbeb0d75265204518c7b46))

## [1.3.3](https://github.com/newdave/sma-ng/compare/sma-ng-v1.3.2...sma-ng-v1.3.3) (2026-04-21)

### Bug Fixes

* expose /dev/dri/renderD128 device node directly instead of bind-mounting /dev/dri ([721feb3](https://github.com/newdave/sma-ng/commit/721feb379f4e6da4f8ec4c466e69f87265caa4c3))

## [1.3.2](https://github.com/newdave/sma-ng/compare/sma-ng-v1.3.1...sma-ng-v1.3.2) (2026-04-21)

### Bug Fixes

* rename sforcedefault to force_subtitle_defaults in mediaprocessor ([d3ca2e4](https://github.com/newdave/sma-ng/commit/d3ca2e40d1208fd9d0f27102d7ef57bdf33397c9))
* set LIBVA_DRIVER_NAME=iHD conditionally on Intel GPU only ([a8d419b](https://github.com/newdave/sma-ng/commit/a8d419b55c5612bcaec2f998a36845ec6db14a31))

## [1.3.1](https://github.com/newdave/sma-ng/compare/sma-ng-v1.3.0...sma-ng-v1.3.1) (2026-04-21)

### Bug Fixes

* require SMA_DAEMON_DB_URL on non-pg profiles; fix SMA_DAEMON_CONFIG path ([b138479](https://github.com/newdave/sma-ng/commit/b13847923d8f2d74a22aeb71daa0125b6e3d98e0))

## [1.3.0](https://github.com/newdave/sma-ng/compare/sma-ng-v1.2.2...sma-ng-v1.3.0) (2026-04-21)

### Features

* add enabled flag to Universal Audio config section ([2241f2e](https://github.com/newdave/sma-ng/commit/2241f2e5d212ba5f25a49994d9d2e835a7bf0f39))

### Bug Fixes

* correct Docker sma user creation, config path, and GPU auto-detection ([37f0d55](https://github.com/newdave/sma-ng/commit/37f0d55f10a4f6adab060be49dfd3e42ed4355e4))
* tag Docker images as latest on push to main ([4ba0e46](https://github.com/newdave/sma-ng/commit/4ba0e462ff6b43b9d6dc9e2044996557c584005e))
* use GHCR image in docker-compose and remove broken postgres port binding ([f467539](https://github.com/newdave/sma-ng/commit/f467539a8040fb0f7cf3071c835cb48d824f630b))

### Documentation

* update documentation for script extraction and Docker fixes ([e5854bf](https://github.com/newdave/sma-ng/commit/e5854bf0454b6de8bf1b5f856b819cab8e82c20a))

## [1.2.2](https://github.com/newdave/sma-ng/compare/sma-ng-v1.2.1...sma-ng-v1.2.2) (2026-04-21)

### Documentation

* codify workflow and commit discipline ([9671215](https://github.com/newdave/sma-ng/commit/96712153d7430606f4f1cb650cb8a4f445ea4ca0))

## [1.2.1](https://github.com/newdave/sma-ng/compare/sma-ng-v1.2.0...sma-ng-v1.2.1) (2026-04-21)

### Documentation

* add daemon error retrieval command ([64aac08](https://github.com/newdave/sma-ng/commit/64aac08299e64d67a27c10154ad496a4dd67e199))

## [1.2.0](https://github.com/newdave/sma-ng/compare/sma-ng-v1.1.4...sma-ng-v1.2.0) (2026-04-21)

### Features

* add path search to jobs list ([d97e46c](https://github.com/newdave/sma-ng/commit/d97e46c4e13e5153fcf20556408edf26643922a7))
* split docker compose profiles by encoder and database ([09b3a2a](https://github.com/newdave/sma-ng/commit/09b3a2afc893af25b53289e07951001c713a04d4))

### Bug Fixes

* harden daemon progress reporting and log discovery ([fe5f211](https://github.com/newdave/sma-ng/commit/fe5f21191129dfc77845dec0d4d5ee90b0f4f480))
* recycle original before restoreFromOutput overwrites input path ([07add3d](https://github.com/newdave/sma-ng/commit/07add3ddc6f19c33f380113db9368305b32763c2))

### Documentation

* add deployment architecture and onboarding guides ([ab82b91](https://github.com/newdave/sma-ng/commit/ab82b91b340b20af6458ae3660215569c0aad62c))

## [1.1.4](https://github.com/newdave/sma-ng/compare/sma-ng-v1.1.3...sma-ng-v1.1.4) (2026-04-20)

### Bug Fixes

* correct qtfs cleanup and recycle bin helper naming ([70b73b8](https://github.com/newdave/sma-ng/commit/70b73b84225fda0218aa6d4d153d75462c996404))
* harden deploy setup and qsv diagnostics ([0626e51](https://github.com/newdave/sma-ng/commit/0626e5192ccad04ed01c954f5562dfcd0c02079e))

### Documentation

* sync Codex and Claude repo guidance ([920b2b0](https://github.com/newdave/sma-ng/commit/920b2b05f9bcdb045f06dd657b33eac64f54824f))

## [1.1.3](https://github.com/newdave/sma-ng/compare/sma-ng-v1.1.2...sma-ng-v1.1.3) (2026-04-19)

### Bug Fixes

* suppress SC2016 for intentional jq variable refs in sma-webhook.sh ([1d941bc](https://github.com/newdave/sma-ng/commit/1d941bc596d01741456f002d0b2f9d3d8e210e5d))

## [1.1.2](https://github.com/newdave/sma-ng/compare/sma-ng-v1.1.1...sma-ng-v1.1.2) (2026-04-19)

### Bug Fixes

* resolve Pyright errors in test_mediaprocessor and test_handler import ([492629b](https://github.com/newdave/sma-ng/commit/492629b867d3428b151ca349d34573052c3e67c4))

## [1.1.1](https://github.com/newdave/sma-ng/compare/sma-ng-v1.1.0...sma-ng-v1.1.1) (2026-04-19)

### Documentation

* replace &lt;repo&gt; placeholder with real GitHub URL ([a2d412e](https://github.com/newdave/sma-ng/commit/a2d412e43ef6f6405f22cf310ae1335b6752adc4))

## [1.1.0](https://github.com/newdave/sma-ng/compare/sma-ng-v1.0.1...sma-ng-v1.1.0) (2026-04-19)

### Features

* upgrade FFmpeg from 8.0 to 8.1 ([93e4995](https://github.com/newdave/sma-ng/commit/93e4995616ce00971eb15d3fa7ea67949d61cf54))

## [1.0.1](https://github.com/newdave/sma-ng/compare/sma-ng-v1.0.0...sma-ng-v1.0.1) (2026-04-19)

### Bug Fixes

* make Intel QSV/oneVPL conditional on amd64 for arm64 support ([5e04cd0](https://github.com/newdave/sma-ng/commit/5e04cd0a592b29138375ff9e4021a054f54e0120))

## [1.0.0](https://github.com/newdave/sma-ng/compare/sma-ng-v0.3.0...sma-ng-v1.0.0) (2026-04-19)

### ⚠ BREAKING CHANGES

* remove SQLite backend; PostgreSQL is now required
* drop SQLite backend; require PostgreSQL
* --db flag and SQLite fallback removed; SMA_DAEMON_DB_URL or daemon.json db_url is now required to start the daemon.

### Features

* add admin dashboard page with database management actions ([93e04f3](https://github.com/newdave/sma-ng/commit/93e04f3cfa03dd85b8eab1b0888a5bc6e6e8b3ab))
* add i915 GPU tuning and plexmatch sidecar scripts ([6e55738](https://github.com/newdave/sma-ng/commit/6e55738ab6d65910160528d0dbbb1b3b3ef7290a))
* add job context propagation to daemon logging (option 2) ([be2c262](https://github.com/newdave/sma-ng/commit/be2c26200ab3c0b26bf600ec33f734d2862d1247))
* add JSON structured logging to daemon file handlers (option 3) ([35dc461](https://github.com/newdave/sma-ng/commit/35dc4619a2c6d6711318e9df60d5e22b92b9cb36))
* add log viewer to dashboard ([6b1d564](https://github.com/newdave/sma-ng/commit/6b1d56416f1ee0b6e6c97990f5d0b231c3e32a62))
* add recycle-bin cleaner thread to daemon ([fb85a4a](https://github.com/newdave/sma-ng/commit/fb85a4a739100796062c10a11434a75d97c82fce))
* add rename task to Makefile and mise.toml ([c3da5f6](https://github.com/newdave/sma-ng/commit/c3da5f6f01388a7998c619e4bebc468fa993fc79))
* add rename_via_arr to mediamanager; wire force-rename in manual.py ([9a7afd4](https://github.com/newdave/sma-ng/commit/9a7afd4f5b7f760a0e337e0dd5311b07c63ef641))
* add rename.py CLI and RenameProcessor for standalone media file renaming ([e121a92](https://github.com/newdave/sma-ng/commit/e121a925a8071baaa26f81c6ce39ac521b1c97c6))
* add startup smoke test for config validation ([613b24d](https://github.com/newdave/sma-ng/commit/613b24d8d93b59903591f9aefd01a6ab181cdce3))
* air-date episode fallback and date-based naming for episode 0 ([4ec3249](https://github.com/newdave/sma-ng/commit/4ec324945725abb384c581743ef3afac07f37e71))
* API key auth, native arr webhooks, and trigger script updates ([69a2f27](https://github.com/newdave/sma-ng/commit/69a2f27d03ed0a970e4162428bb8e86b9f7d419d))
* drop SQLite backend; require PostgreSQL ([04a7d7b](https://github.com/newdave/sma-ng/commit/04a7d7b1687a43485af70a02be7cdb739a79a082))
* drop SQLite backend; require PostgreSQL ([d87d4e5](https://github.com/newdave/sma-ng/commit/d87d4e5e5bd0f242ba0bcb106d853be13c5e6efc))
* multi-profile config deployment with per-service credential stamping ([d224218](https://github.com/newdave/sma-ng/commit/d2242182d6f6b146f7a15b3362f526d185e97aa3))
* naming template improvements ([93dde33](https://github.com/newdave/sma-ng/commit/93dde33896375fea64f378b9acb123f3cdd4c67e))
* native Sonarr/Radarr webhook endpoints ([e0e26fd](https://github.com/newdave/sma-ng/commit/e0e26fd339929a61af874eaf1769fafb5db2527b))
* overhaul Docker image and compose for multi-arch, Intel QSV, GPU group resolution ([b0b4faf](https://github.com/newdave/sma-ng/commit/b0b4faf01b127d998af47f6ab7bbb60235f4082c))
* remove SQLite backend; PostgreSQL is now required ([6ef6a53](https://github.com/newdave/sma-ng/commit/6ef6a531bd3f8a281f4bceadb4bfc6de5033874b))
* tiered bitrate encoding profiles and codec refinements ([6faf936](https://github.com/newdave/sma-ng/commit/6faf936dfe9c8ffc0434cc0de0ee916b6c49b5b3))
* update naming templates and defaults in sample configs ([c48e2b9](https://github.com/newdave/sma-ng/commit/c48e2b99e391c1102c70c5f3183d5da1fe83b75a))

### Bug Fixes

* array-safe auth headers and HTTP error handling in trigger scripts ([0c2570f](https://github.com/newdave/sma-ng/commit/0c2570ff8a863dd8a2579768b9250941d5c7b252))
* collect all -vf parts into a single comma-joined filter chain ([0e7d3da](https://github.com/newdave/sma-ng/commit/0e7d3da5d13a36d9c3fbb0c991aa5d37c88b2585))
* demote noisy per-job worker log lines from INFO to DEBUG ([e5842f7](https://github.com/newdave/sma-ng/commit/e5842f72206d3b5da857a8b1d821e03b4a2c0947))
* pass disable_existing_loggers=False to fileConfig to preserve existing handlers ([a3aa96c](https://github.com/newdave/sma-ng/commit/a3aa96c408f8fbf5a83c1de954b575f652b7bf50))
* pretty-render Output Data log entries; inject job_id into config log handlers ([6e69bac](https://github.com/newdave/sma-ng/commit/6e69baceaca249c6d04a5ea0de60470bead06fbc))
* remove self-approval from auto-merge job ([f8cf207](https://github.com/newdave/sma-ng/commit/f8cf2073232c6c5f0b20ab206cf94638ff27dc72))
* remove TimeoutStopSec=infinity from systemd unit ([6f094c2](https://github.com/newdave/sma-ng/commit/6f094c2aae55e00a407212a8cb99e61e461d9d1f))
* resolve CI failures and release.yml YAML error ([7eef8cf](https://github.com/newdave/sma-ng/commit/7eef8cfedfc3980f3949048632db8f229049b9b2))
* set TimeoutStopSec=10 in systemd unit ([4979a19](https://github.com/newdave/sma-ng/commit/4979a19a4b36a5a6566e9facf022b6ad7bf8de2a))
* sync daemon log path in logging config on write; add custom hooks template ([9d1aa37](https://github.com/newdave/sma-ng/commit/9d1aa37a502fabb0ca4420e1c25ac3cd297c8cf3))
* use SIGKILL in deploy:restart to bypass graceful drain ([5613dc0](https://github.com/newdave/sma-ng/commit/5613dc038231cf0848560f55518fe40da19bd425))
* use venv python shebang in daemon.py and update.py ([2bffcd6](https://github.com/newdave/sma-ng/commit/2bffcd64f21b0e12a12e75919d8523ba83806834))

### Documentation

* add /logs endpoints, log viewer, and sync API reference ([4b5f80f](https://github.com/newdave/sma-ng/commit/4b5f80f21562a66a0431b4b133ea49779e92dd64))
* add git commit workflow rules to CLAUDE.md ([22f8665](https://github.com/newdave/sma-ng/commit/22f866586adda0b9d5e2777743c8f5a7068281b5))
* split documentation into focused pages; update README and CLAUDE.md ([7ceafe4](https://github.com/newdave/sma-ng/commit/7ceafe4526df7b28e92d8a5afd67c6128f6f65ac))
* sync docs, sample configs, and update tests ([aa3408b](https://github.com/newdave/sma-ng/commit/aa3408b91ed3fe7135d8b19d2997ec93a0895c98))
* update for PostgreSQL requirement, new features, and hardware accel ([8f0052d](https://github.com/newdave/sma-ng/commit/8f0052dbf072c1d867312fcd2e61af6a4084bc5a))

## [0.3.0](https://github.com/newdave/sma-ng/compare/sma-ng-v0.2.0...sma-ng-v0.3.0) (2026-04-03)

### Features

* add /reload, /restart endpoints and SIGHUP graceful restart ([b939b12](https://github.com/newdave/sma-ng/commit/b939b1261de4fbdd1609ee756b79fb166cc2fce3))
* add configurable QSV look-ahead, B-frames, ref-frames; add OpenAPI spec and CI validation ([3881bc3](https://github.com/newdave/sma-ng/commit/3881bc3b6e7a5d4c02ce416a7e865d233254dd78))
* add job priority queue ordering via dashboard ([e19b59d](https://github.com/newdave/sma-ng/commit/e19b59d0fc924bb705edc13536bf47133c7f0c41))
* remote restart/shutdown via PostgreSQL pending_command ([f785b3a](https://github.com/newdave/sma-ng/commit/f785b3ab24979e8c20fc21e86140159997d0a6e5))
* show cluster node status on dashboard via PostgreSQL ([3c3cc65](https://github.com/newdave/sma-ng/commit/3c3cc65e3566dee5c1cd5bc28a7f9fd60c81cb61))
* skip .mp4 files in filesystem scanner; add per-path enabled flag ([9a29bd1](https://github.com/newdave/sma-ng/commit/9a29bd16962c1e6b12a09eed30db73624192b690))
* update sma-webhook.sh to cover all daemon endpoints ([742bed4](https://github.com/newdave/sma-ng/commit/742bed43ac7c7f1e354c230b7ebc36e8ab5f72ad))

### Bug Fixes

* add version tag trigger to docker workflow ([8732843](https://github.com/newdave/sma-ng/commit/8732843cad2d638147fe4226414cf1af3eaf5144))
* flush response buffer before triggering shutdown/restart ([790ab9d](https://github.com/newdave/sma-ng/commit/790ab9d65e7f2c4c39917657015262bd6a6987c4))
* update QSV defaults and clarify restart message ([8534d17](https://github.com/newdave/sma-ng/commit/8534d171794ab0503ae82178e4007ed05f1dc287))

## [0.2.0](https://github.com/newdave/sma-ng/compare/sma-ng-v0.1.2...sma-ng-v0.2.0) (2026-04-01)

### Features

* add /dashboard endpoint; redirect / to /dashboard ([a6305db](https://github.com/newdave/sma-ng/commit/a6305db70d00809f20d2a0a80f20bd326b3db706))
* multi-worker concurrency, graceful shutdown, dynamic Docker config ([81a904c](https://github.com/newdave/sma-ng/commit/81a904c56a2ee78aea5e195ac8ce22a383ddfddc))

### Bug Fixes

* abort conversion early when output directory cannot be created ([6d0309f](https://github.com/newdave/sma-ng/commit/6d0309f37f47e490440c77eee266ef28a3d20897))
* check for existing UID/GID before creating user and group ([e9d8666](https://github.com/newdave/sma-ng/commit/e9d86661ea57cf68096c2780c2837eea1e1b53db))
* enforce max-workers=1 to prevent hardware encoder contention ([721032e](https://github.com/newdave/sma-ng/commit/721032e298b9c5da76b94bef0d8b59931038d55a))
* groupadd -f to tolerate GID 1000 already existing in ubuntu base ([94d1ccc](https://github.com/newdave/sma-ng/commit/94d1ccc96dc063fb1d987e3c83ed07e766289e1c))
* handle missing default subtitle language in setDefaultSubtitleStream ([e79f0f1](https://github.com/newdave/sma-ng/commit/e79f0f152a957af5a294995918aee826d388a371))
* optimize github actions workflows ([fe9c9df](https://github.com/newdave/sma-ng/commit/fe9c9df6c4c0d95a00cc8c9f0f1bdf6a31343afc))
* remove --db-url CLI flag to prevent credentials appearing in ps output ([7afdcb9](https://github.com/newdave/sma-ng/commit/7afdcb987ce8fc0e4fbbe4f9ff8223e689c07169))
* remove existing UID before useradd to avoid duplicate-UID conflict ([3ca5bdb](https://github.com/newdave/sma-ng/commit/3ca5bdb75cbc7cb4997198560351ef7a954745ef))
* remove logging to config/sma.log ([863307c](https://github.com/newdave/sma-ng/commit/863307c3a13eb86e35ae3e5cb74347f132a0b59f))
* simplify user creation — ensure UID/GID exist, skip if already present ([02e8229](https://github.com/newdave/sma-ng/commit/02e8229a82a2b34fe65124716af653b978591508))
* specify docker/Dockerfile path in docker workflow ([d4db6a3](https://github.com/newdave/sma-ng/commit/d4db6a350c1e25f63132c07abffcd6134d74b8ec))
* suppress software encoder params (-x265-params, -x264-params) for HW codecs ([32fa74a](https://github.com/newdave/sma-ng/commit/32fa74aab53ce1475254b2872ee10021dc33e22b))
* UID and GID resolution ([8b108a9](https://github.com/newdave/sma-ng/commit/8b108a98763c8a15b2fd5b176a07b2418f09f542))
* validate profile values for QSV codecs to prevent invalid options ([fa95206](https://github.com/newdave/sma-ng/commit/fa95206036bbf36386056d03cb38b9637c5ec18b))

### Documentation

* add docstrings to converter base classes, ffmpeg.py, and **init**.py ([75decfd](https://github.com/newdave/sma-ng/commit/75decfdf93c9a9cf2112b4982a2084e5121a012c))
* add docstrings to MediaProcessor (mediaprocessor.py) ([13db344](https://github.com/newdave/sma-ng/commit/13db344a3805dfe822871335dd69b736ceb84a2c))
* add docstrings to Metadata class (metadata.py) ([5f8dfd9](https://github.com/newdave/sma-ng/commit/5f8dfd93d202224ac63fa27a33e5d835955acb16))
* add docstrings to readsettings, manual, postprocess, lang, plex, log, update, extensions ([caca227](https://github.com/newdave/sma-ng/commit/caca2277c2a5f4164e0dfb8950a10349df21d491))
* add remaining docstrings and mark documentation plan complete ([316416a](https://github.com/newdave/sma-ng/commit/316416a8dea1fcd921b977986b83544960f1698a))
* mark Phase 7 complete in codebase refactor plan ([d5a2d1d](https://github.com/newdave/sma-ng/commit/d5a2d1ddac7834c238dfb44e0226171c753a81fd))
* mark refactor plan tasks 1-10 complete; task 11 (SubtitleProcessor) still pending ([77100d0](https://github.com/newdave/sma-ng/commit/77100d03e2e22525af9a467beb642e39735720ab))
* overhaul README and add AGENTS.md for Codex guidance ([a7dea87](https://github.com/newdave/sma-ng/commit/a7dea87c69839a1c3bdc178c96d532b303b8f926))
* remove completed codebase refactor plan ([dd28501](https://github.com/newdave/sma-ng/commit/dd28501d95ce72b1b753a7293ab7e761e278552b))
* update CLAUDE.md for multi-worker concurrency, shutdown, and release flow ([d8a8b9e](https://github.com/newdave/sma-ng/commit/d8a8b9ee52de37ced01d2f66051cbc168ff78b8f))
* update for triggers/ refactor, /dashboard endpoint, and config path changes ([da9395c](https://github.com/newdave/sma-ng/commit/da9395cc9d4169079093c791828d78b5df881ecc))
