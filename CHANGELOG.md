# Changelog

## 1.9.0 - 2026-12-29

- Export Windows folder settings, schedules and upload records without session credentials. Restore to a fresh, paused profile with a separate login and explicit confirmation.
- Keep cloud-only files safe from mirror deletion until their local counterparts have been recorded on the new installation. Android receives the matching version number.

## 1.8.2 - 2026-12-29

- Keep daily retries for nonempty files running when the cloud repeatedly fails to allocate empty uploads. Report the deferred items separately and retry them on the next run.
- Bound listing requests by the reported count, follow actual pagination and fall back to folder reads after a late page failure. Update pending rows in one scoped database operation.
- Retry incomplete verification downloads with fresh metadata. Full-length content mismatches remain errors. Android receives the matching release version.

## 1.8.1 - 2026-12-29

- Desktop: read independent cloud directories concurrently when bulk listing fails. Run existing-file verification downloads outside the shared layout lock with up to four concurrent reads.
- Complete nonempty files first in the daily queue, including previously indexed files missing in the cloud. Empty files remain eligible for upload and retry.
- Batch more unchanged records and avoid building unused recovery manifests in mirror mode. Android receives the matching release version.

## 1.8.0 - 2026-12-28

- Windows: use a fresh directory listing shared by unconfirmed writes between retry passes. Prioritize other directories when consecutive failures are confined to one destination.
- Avoid an expensive final inventory walk on incomplete mirror runs when bulk listing failed. Index per-run progress and load file reports only on demand.
- Surface daily results on the dashboard, separate run progress from global volume comparison, and filter reports by failures or deferred files.
- Restrict browser access to private status responses and reject ambiguous request headers and JSON settings.

## 1.7.15 - 2026-12-21

- Continue Windows sync after separate cloud outages whenever files make progress between them. Files interrupted before processing stay in the retry queue.
- Bound retries for failed cloud listing pages before moving to the existing fallback.

## 1.7.14 - 2026-12-19

- Isolate conflicting cloud names so unaffected files can sync, while suppressing cloud cleanup and full completion when the inventory is ambiguous.
- Retry temporary DNS lookup failures during transfer without relaxing destination validation.

## 1.7.13 - 2026-12-19

- Retry incomplete nightly jobs in their configured window, including files that were still changing. Recover interrupted nightly items as deferred.
- Finish cloud comparison using individual folder listings if recursive listing is unavailable. Do not mark a nightly run complete until its remaining files are confirmed.
- Start a newly configured overnight job in the current window when it is already open.

## 1.7.12 - 2026-12-19

- Keep new and changed files first during Windows nightly sync even if the provider's recursive listing fails. Previously indexed files still require a cloud check.

## 1.7.11 - 2026-12-01

- Interrupted syncs now resume instead of restarting: a short provider outage pauses the run and the remaining files continue in the same pass, instead of triggering a fresh full rescan.
- `start-upload` is retried on 429/500/502/503/504 like read requests; other writes are never replayed, so a retry cannot create duplicate objects.
- A failed bulk listing is retried before falling back to per-folder listing, and the fallback no longer stays latched for the rest of the night.
- Match percentage is computed from eligible bytes and files only (the lower of the two ratios, capped at 100), so exclusions no longer pull the gauge down and it cannot exceed 100%.
- Leftover queued or processing rows are settled to deferred when a run ends, so the next run retries them instead of showing stale work.
- The panel shows the real match percentage plus separate byte and file ratios.
- Files already identical on both sides are settled in one batch before transfers start, so nightly runs no longer re-queue the same backlog and reach new files first.
- Mirror mode replaces a same-name cloud object whose size differs instead of failing that file on every run; no duplicate object is created.
- Shutdown waits at most 20 seconds for a stuck worker and then exits, so an upgrade or restart can never hang on the instance lock.

## 1.7.10 - 2026-11-29

- A failed bulk listing no longer aborts the whole folder: listing pages are fetched with bounded retries and then reported as a warning, and the remaining files still upload.
- Cloud listings run concurrently and are shared between the sync planner and the audit, cutting the number of listing round-trips per run.
- Directory links, junction points and files that were still being written are no longer counted as errors; deferred files are retried on the next turn.
- Provider failures record the endpoint and HTTP status, and the panel shows the last cloud error instead of a generic message.
- File details keep only the most recent runs, so the panel and the local database no longer carry millions of stale rows.

## 1.7.9 - 2026-11-25

- Windows daily sync processes new, changed or potentially missing files before likely unchanged files within the same time window.
- Keep three daily runs and their file details available even when hourly runs fill the recent history.
- Android build is versioned alongside Windows; its sync logic is unchanged.

## 1.7.8 - 2026-11-22

- Windows daily runs can reuse unchanged file fingerprints when the current cloud ID and size still match and full verification is off.
- On expiry of a daily window, retain successful transfers and report remaining queue entries as deferred separately from actual file errors.
- Show run start and finish, and avoid displaying stopped measurements as in progress.
- Android build is versioned alongside Windows; its sync logic is unchanged in this release.

## 1.7.7 - 2026-11-18

- Renew expired access before checking quota on Windows and show the outcome next to the refresh button.
- Give due daily syncs priority and keep their time windows and retries independent of instant syncs.
- Add a manual capacity check to Android and clear its cached figures when changing accounts.

## 1.7.6 - 2026-11-18

- Open the Abre Hamrahi website from the header logo on Windows and Android.
- Keep the local panel open in its own tab; Android handles a missing browser gracefully.

## 1.7.5 - 2026-11-16

- Added in-app GitHub release checking and update installation flow.
- Windows and Android block new sync runs once a newer stable release is 30 days old, retaining the known deadline offline.
- Validate platform asset name, HTTPS source, size and SHA-256; Android also validates the APK signing identity. Downloads run in bounded background workers.
- Android downloads the official APK and opens the system installer confirmation.

## 1.7.4 - 2026-11-16

- Refreshed Android dashboard with cards, active navigation and clearer progress.
- Added Android daily synchronization start and end windows.

## 1.7.3 - 2026-11-16

- Add a start/end time window to every daily folder schedule.
- Allow overnight windows such as 20:00–08:00 and stop an automatic pass at the configured end while preserving successful files for the next run.
- Keep legacy daily schedules compatible with a 23:59 end until the owner chooses a narrower window.
- Add scheduler, window-boundary and UI regression coverage.

## 1.7.2 - 2026-11-14

- Exclude explicitly historical native versions from current folder listings on Windows and Android, preserving provider history and guards against genuine duplicate current names.
- Persist fresh whole-folder volume measurements during uploads and on cancellation; recover the newest observation after restart or a failed final inventory.
- Withhold the volume percentage when folder scope has changed or local size cannot be measured reliably.
- Add regression coverage for version filtering, history-only pagination, malformed version flags and restart recovery.

## 1.7.1 - 2026-11-14

- Align account quota precision with the provider's two-decimal display; clearly distinguish remaining space from used space and percentage.
- Show quota observation seconds and exact remaining bytes on hover; preserve asynchronous refresh and stale-value warnings.
- Match Android quota precision and show its last observed used/total capacity alongside remaining space.

## 1.7.0 - 2026-11-14

- Save per-folder instant/daily schedules independently while uploads continue; preserve the running pass and durable daily deadlines.
- Make guarded local-to-cloud mirror the default: native replacement at the original path, native trash for removals after a successful full scan, no custom history or manifest uploads.
- Preserve old history and explicit legacy versioned configurations; never permanently delete or empty provider trash.
- Bundle IRANSansX fonts and application icons; show physical local/cloud folder volumes, file sizes, account quota freshness, process stages, retryable errors and reports.
- Improve throughput with bounded concurrent files/parts, pooled HTTPS, cached listings and source fingerprints; require fresh finalized metadata before indexing uploads.
- Update Android with native replacement/trash, independent schedules, local fonts, byte progress, volume/quota gauges, paginated file records and file-specific retry.
- Verify synthetic live replacement/trash without touching personal content; validate Windows packages and signed Android builds. Physical-phone validation remains outstanding.

## 1.5.0 - 2026-11-11

- Keep folder selection and preparation available during uploads; preserve save guards around active jobs and continue progress polling while the chooser is open.
- Add a Windows notification area icon with open/exit controls, graceful cleanup and Explorer-restart recovery.
- Remember an explicitly migrated desktop profile so installed launches, shortcuts and optional startup use its original account, state and port.
- Derive the reported release from the package version rather than a separate hardcoded value.
- Add a signed native Android APK with Storage Access Framework folder selection, Keystore-protected sessions, version preservation, SHA-256 verification, recovery journals, foreground monitoring and scheduled background jobs.
- Document Android storage/battery limits and physical-device validation still required for the first Android build.

## 1.4.0 - 2026-11-11

- Package the Windows runtime, native file watcher and folder chooser in a per-user installer and portable bundle.
- Validate real install, repeat launch, repair and uninstall in isolated profiles without Python on PATH.
- Audit runtime bundles for private state, credentials and absolute developer paths.

## 1.3.1 - 2026-11-11

- Show per-file failures, readable byte units, progress and automatic-retry status.
- Preserve failed and deferred rows across retry and recover interrupted work.

## 1.3.0 - 2026-11-11

- Add a start-or-open desktop launcher, duplicate-click serialization and Windows Shell shortcut creation.
- Process affected file paths in change-triggered runs after a successful baseline; preserve edits arriving during transfers.
- Keep full reconciliation for structural changes, restart, configuration, queue overflow and periodic integrity checks.
- Retry transient monitor failures without silently losing the scheduler.
- Add private session/key/test directories to new-install exclusions; preserve existing configured exclusions.
- Document broad project sources, explicit exclusions and partial recovery manifests.

## 1.2.0 - 2026-11-08

- Add a confirmed Exit application button in Settings and a protected local `shutdown` API action.
- Stop new work, cancel active backups cooperatively, and preserve completed records, settings and login during cleanup.
- Reject exit while a folder chooser is open; prevent a chooser from starting after exit is requested.
- Keep an exit acknowledgement visible and stop UI polling after the request succeeds.
- Test cancellation during an active transfer, HTTP trust boundaries, UI confirmation, real process exit and reopening saved state.

## 1.1.0 - 2026-11-08

- Preserve original file names exactly; reject provider name changes instead of silently accepting them.
- Migrate indexed legacy folder/file names in place, with full file hash checks and conflict stops.
- Move verified predecessors into separate history without overwrite/delete; reuse archived content on reversion.
- Reuse identical manifests and keep them outside the visible source tree.
- Reconcile ambiguous rename/move responses with reads; stop rather than blindly replay a write.
- Document source copies versus content versions and safe review of existing duplicates.
- Verify legacy rename, both content versions, and unchanged-run reuse against isolated synthetic data on the real provider (November 7, 2026).

Stop the old process and preserve the private index before upgrading. Both old and new trees already existing together require manual review; migration does not merge or delete them.

## 1.0.0 - 2026-11-05

- Separate account, folders, settings, processing, and reports pages.
- Preserve source folder names exactly, including nested folders; default new cloud roots to the computer name.
- Add opt-in Windows logon startup, scoped to the current user and private state directory.
- Show live stages, all eligible files through paginated reports, per-file errors, and isolated retry.
- Preserve partial results and recover interrupted runs; local file links select recorded files in Explorer without executing them.
- Promote the application to its first main release. The provider integration remains unofficial.

### Upgrade from 0.2

The new folder layout omits the old ID/hash suffixes on cloud folders. Existing cloud backups remain available; the first run with the new layout may upload another copy. Folders with the same name must be selected separately under distinct cloud roots. Existing custom cloud roots are retained.

## 0.2.0 - 2026-11-05

- Display the requested Abre Hamrahi API product name and provide the `abre-hamrahi-api` launcher while retaining older command aliases.
- React to file changes with debounce, retained pending work, bounded retry, periodic integrity checks, and pause/resume controls.
- Use optional native filesystem notifications with a standard-library polling fallback.
- Open the folder picker in a dedicated Python GUI process, independent of PowerShell execution policy.
- Cover Windows canonical paths, concurrent edits, retry, pause, and automatic uploads with synthetic regression tests.

## 0.1.0 - 2026-11-04

- Initial public release of the standalone local Abr Hamrahi API panel.
- Versioned, one-way uploads with SHA-256 verification and no cloud deletion.
- SQLite read-only snapshots, bounded multipart streaming, cancellation, quota checks, and offline preview.
- Windows DPAPI session storage and a single-instance state-directory lock.
- Loopback-only panel with fixed assets, CSRF and Origin checks, body limits, safe error responses, and no telemetry.
- Synthetic offline regression and HTTP trust-boundary tests.
- Renamed the public product and added an explicit loopback peer check plus browser isolation headers.
