# Changelog

All notable changes to BackMeUpScotty are documented in this file.

## [Unreleased]

## [0.3.0] - 2026-12-07

### Added

- Support for backing up to 2 destination locations simultaneously (primary `LOC 1` and optional secondary `LOC 2`), with independent incremental delta checks per destination, automatic duplicate-path deduplication, and partial-failure fault tolerance.
- Clear (`X`) buttons next to each destination input and dual-destination indicators in the transfer deck, completion card, and system tray summaries.
- End-to-end tests covering dual-destination full, incremental, asymmetric, deduplicated, fault-tolerant, and config persistence scenarios.

## [0.2.0] - 2026-10-26

### Added

- Initial public source release.
- Git, contribution, security, and third-party licensing documentation.
- A canonical `VERSION` file displayed in the application interface.

### Changed

- Replaced the custom packaging script with a documented direct PyInstaller build command.
- Migrated dependency management, development commands, and CI to UV.

### Fixed

- Prevented multiple running instances from registering duplicate system-tray icons.
