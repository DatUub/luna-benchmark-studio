# Luna Benchmark Studio telemetry and privacy contract

This document is the open schema Luna shows before linking to actiVIty. It
describes exactly what a scrubbed draft can contain, what never leaves the
tester machine, how on-device scrubbing rewrites private substrings, and what
happens when the server double-check finds something missed. The scrub rules
live in `scrub.py` (bundled with Studio and shipped standalone in the manual
fallback kit); testers can read both files and verify the behavior directly.
Nothing in this contract relies on a promise.

Companion sources, all fully open source:

- `scrub.py` — on-device PII scrubber and server double-check scanner.
- `activity_client.py` — stdlib-only client for the Luna pairing, assignment,
  unlink, and draft-upload endpoints.

## Opt-in switches (all default OFF)

Luna connection behavior is opt-in, never opt-out. Every switch in
`activity_settings` defaults to `False`:

| Switch | Default | Effect when ON |
| --- | --- | --- |
| `connect_activity` | OFF | Master switch. Allows fetching claimed assignments and sending drafts. OFF means zero fetching and zero sending: no socket is opened. |
| `send_screenshots` | OFF | Screenshots may be included in scrubbed drafts. OFF strips them on-device before a draft is saved. |
| `auto_send_runs` | OFF | Finished runs send automatically at bench end, with automatic retry of failed sends. OFF means manual retry only, one attempt per Send click. |
| `check_github_updates` | OFF | Luna may check GitHub releases for Studio updates. OFF means launching Studio makes no GitHub release requests. |

Linking additionally requires accepting the transparency screen, which lists
this contract. Unlinking clears the local token; Discord claims and manual
kit runs are unaffected.

## Fields collected and sent in a scrubbed draft

A draft uploaded to `POST /luna/drafts` contains only the following, after
on-device scrubbing:

- **Hardware class info**: GPU model and vendor, CPU model, system RAM, VRAM,
  OS name and build. This is the `pc_info` object (`pc-info.json` contents
  with private fields removed; see below).
- **FPS, frametime, and pacing metrics per pass**: average FPS, min/max FPS,
  1% and 0.1% lows, frame counts, pass durations, and per-pass breakdowns
  from PresentMon and the results screen.
- **Gate receipts**: G1–G4 and Item 5 statuses with the overall gate verdict.
- **Fair-check status**: whether console values were held (`consoleValuesHeld`)
  and related fair-check outcomes.
- **Crash flags**: whether the run crashed or was cancelled, plus the failure
  kind when known.
- **Scrubbed crash log lines**: log text with private substrings replaced.
  Log lines stay intact for debugging, including module names and error codes
  (for example `DXGI_ERROR_DEVICE_REMOVED`, `0x887A0005`, faulting module
  names), so developers can diagnose crashes from the draft.

Draft request shape:

```json
{
  "run_code": "AV-...",
  "console": "S",
  "crashed": false,
  "pc_info": { "gpu": "...", "cpu": "...", "ram_mb": 0, "vram_mb": 0, "os": "..." },
  "payload": { "files": { "logs/runtime.log": "scrubbed text ..." } }
}
```

### Never collected or sent

The following never leave the tester machine, in any draft, crash bundle, or
request:

- Windows usernames and user-domain values
- PC/host names
- Home folder paths (anything under a user profile folder)
- Serial numbers, MAC addresses, and IP addresses
- Unscrubbed logs (anything that has not passed through `scrub.py`)
- Memory dumps (`.dmp`, `.mdmp`) and trace captures (`.etl`, `.evtx`)

Dumps and traces are stripped at pack time in the FairBench kit and again when
Studio builds a draft, regardless of opt-in switches.

## On-device scrubbing (Kelvaroq style)

Scrubbing replaces only the private substrings and leaves the surrounding log
line intact:

| Token | Replaces |
| --- | --- |
| `[folder]` | Home folder paths, user profile paths, and other local folder paths |
| `[user]` | Windows usernames and host/user environment values |
| `[redacted]` | Emails, tokens, secrets, serial-like values, MAC and IP addresses |

Rules implemented by `scrub.py`:

- Windows paths under `Users` or `Documents and Settings`, POSIX paths under
  `/home` or `/Users`, quoted variants, and URL-encoded variants become
  `[folder]`.
- Environment-style `username=...`, `computername=...`, `hostname=...` and
  similar key/value pairs become `[user]` (value only; the key stays).
- Known secret shapes (bearer/basic tokens, API keys, JWTs, Discord tokens
  and webhook URLs, PEM private keys, GitHub/AWS/Google token patterns, and
  `password=`/`api_key=` style pairs) become `[redacted]`.
- The keys `pcname`, `computername`, `hostname`, `username`, `user`,
  `serial`, `serialnumber`, `mac`, `macaddress`, `ip`, `ipaddress`,
  `userdomain`, `home`, and `userprofile` are dropped from `pc_info` JSON
  entirely instead of being sent in any form.
- `scrub.py` works on whole ZIP archives (including nested archives), text
  and log files, and JSON payloads, and reports per-file replacement counts
  by category (`folder_paths`, `user_fields`, `emails`, `tokens`,
  `network_ids`).

Finished runs save first as local scrubbed drafts under Studio's data folder
(`drafts/<draft_id>/`). Each draft manifest records per-file replacement
counts plus a total, the scrubbed text of every file, and a pre-send
`scan_payload_for_pii` result. Testers preview the full scrubbed text of every
file before anything sends.

## Quarantine behavior

The actiVIty server re-scans every upload with the same `scrub.py` before
accepting it:

- Any hit quarantines the upload: nothing publishes, the Lead sees hit counts
  only in the staff audit channel, and the tester is notified to fix the
  draft and resend. The upload response is
  `422 {"quarantined": true, "pii_counts": {...}}`.
- A draft uploaded after its claim expired returns
  `202 {"late": true, "awaiting_lead_override": true}` and counts only if a
  Tester Lead or Trusted accepts the logged late override in Discord.
- Unsent local drafts whose claim expiry has passed flip to `dead_expired`;
  Send is blocked with a note that a Lead late-draft override in Discord is
  required. Client-side expiry is enforced before any upload attempt too.
- Other server rejections keep their meaning: `401` invalid or revoked
  token, `404` claim not found, `409` claim not accepting drafts (including
  duplicate console drafts), `422` hardware profile mismatch
  (`hardware_profile_mismatch`).

## Manual fallback

Testers not using Luna linking can still claim in Discord, run the old kit
with the claim code, scrub on-device with the standalone `scrub.py` shipped in
the kit (`python3 scrub.py run.zip -o run-scrubbed.zip`), and upload the ZIP
by hand. The same validation and Lead publish click apply.
