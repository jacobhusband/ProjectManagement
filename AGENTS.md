# Adding deliverables to ACIES Project Management

When the user asks to review emails and propose potential new projects, deliverables, or deliverable updates, stage them in the app's **AI Intake Proposals** queue so the user can review and confirm each addition in the UI before it is written to `tasks.json`.

Only edit `tasks.json` directly when the user explicitly asks to bypass the review queue and write immediately to the database.

## Preferred workflow: Stage proposals for UI confirmation

- **Read active projects (read-only)** from `%USERPROFILE%\Documents\ProjectManagementApp\tasks.json` to match existing project `id`, `name`, `path`, and existing deliverable names.
- **Write a new JSON file** (for example `YYYY-MM-DD-outlook-intake.json`) into `%USERPROFILE%\Documents\ProjectManagementApp\intake_queue\`.
  - This is safe while the desktop app is running — the app auto-detects dropped `.json` files in `intake_queue/`, moves processed files to `intake_queue/processed/`, lights up the header **AI Intake Proposals** inbox badge, and only writes to `tasks.json` after the user clicks **Confirm** in the Review dialog.
  - If the AI model does not have local filesystem access (e.g., web chat), return the exact JSON block below so the user can save it as a `.json` file in `intake_queue\`. (The inbox has no paste box; its only action is **Review Outlook with Codex**.)
- **Supported proposal types**:
  - `"new_deliverable"` — add a deliverable to an existing project
  - `"new_project"` — create a new project (with optional initial deliverable(s))
  - `"update_deliverable"` — append notes/tasks or update due date/status on an existing deliverable
- **Proposal JSON schema**:
  ```json
  {
    "proposals": [
      {
        "type": "new_deliverable",
        "confidence": "high",
        "summary": "Brief rationale explaining why this email creates or updates work",
        "project": {
          "id": "251406",
          "name": "BofA - Peppertree Plaza",
          "nick": "",
          "path": ""
        },
        "targetDeliverableName": "",
        "deliverable": {
          "name": "Record Documents",
          "due": "",
          "status": "In progress",
          "notes": "Source context from the email.",
          "tasks": []
        },
        "email": {
          "subject": "RE: 251406 Record Documents",
          "sender": "Joseph Omole <jomole@example.com>",
          "receivedAt": "2026-11-11",
          "url": "https://outlook.office.com/mail/id/...",
          "excerpt": "Short relevant quote from the email"
        }
      }
    ]
  }
  ```
- **Email & date rules**:
  - Use the Outlook Email connector to gather subject, sender, received date, Outlook web URL, and relevant quote.
  - Distinguish an expected request date from a delivery deadline. Leave `due` as `""` when no deadline is stated. Use `MM/DD/YYYY` when a deadline is stated. Do not invent scope or promise a delivery date.
  - Use `"In progress"` for new inbox deliverables, including initial deliverables on new projects. Leave `status` as `""` on `"update_deliverable"` unless the email changes the status. Allowed values are `"In progress"`, `"Waiting"`, `"Pending Review"`, `"On hold"`, `"Complete"`, `"Completed (by others)"`, and `"Delivered"`.

## Direct edit fallback: Locate the project and source

When the user explicitly asks to add a deliverable directly to `tasks.json` without using the staging queue:

- On this Windows installation, the active project list is `%USERPROFILE%\Documents\ProjectManagementApp\tasks.json`. Confirm against `main.py:get_app_data_dir` and `TASKS_FILE` if the app changes. Do not substitute the redirected OneDrive Documents folder returned by the Windows known-folder API.
- The file contains a JSON array of projects. Match the intended project by its `id`, `name`, and, when useful, `path`. Add to that project's `deliverables` array. Check for an existing matching deliverable before creating one.
- For email-based requests, use the Outlook Email connector to find the relevant recent email. Use its subject, sender, received date, and available content to establish scope and timing. Include useful source context and the Outlook message link in a deliverable note.
- Distinguish an expected request date from a delivery deadline. Leave `due` blank when no deadline is stated. Do not invent scope or promise a delivery date.

## Save safely

- Prefer the app's supported workflow when available: `createDeliverable(seed)`, append to `project.deliverables`, then `await save()`. The Add Deliverable command asks for description and due date; the date may be skipped.
- When directly editing the data file, ensure the app is closed to prevent its in-memory state from overwriting the edit. If its state is uncertain, ask whether it is closed or use an authorized live app workflow.
- Re-read the latest file immediately before the edit. Preserve a byte-for-byte backup in an appropriate local backup location. Add only the requested deliverable and preserve every existing project and field.
- Match the current schema in `script.js:createDeliverable` and `normalizeDeliverable`; do not import `main.py` just to inspect constants because importing may initialize app resources.
- Use a new `dlv_` UUID. Typical fields: `name`, `due`, `notes`, `page`, `noteItems`, `tasks`, migration flags, `statuses`, `statusTags`, `status`, attachment/link/email fields, pinning fields, workroom fields, `appliedChecklists`, and `checklistContext`.
- Deliverables use one `due` date. Older records migrate using the hard deadline when present, otherwise the soft date; original paired dates are retained in `legacyDueDates`.
- Keep notes consistent between `notes` and `noteItems`, and keep all status representations consistent. For a deliverable awaiting a formal request, `status: "Waiting"`, `statuses: ["Waiting"]`, and `statusTags: ["waiting"]` are appropriate. Use the context to choose other statuses.
- Store due dates in the app's current format (normally `MM/DD/YYYY`), or an empty string. A note item normally has `text`, `pinned`, `dueDate`, `attachments`, `links`, `emailRefs`, and `emailRef`.
- Before replacement, assert that removing the newly appended deliverable reproduces the original parsed data exactly. Check that the file has not changed since it was read. Write to a temporary file in the same directory, flush it, and replace atomically.
- Request sandbox escalation through the execution tool if the app data directory is outside writable roots. The user's request authorizes the deliverable addition; do not ask for redundant task confirmation.
- Re-read the saved file and verify the new deliverable, project ID, status, dates, and preservation of existing data. Report completion concisely.

## Confirmed example

On November 11, 2026, project `251406` (BofA - Peppertree Plaza, 5590 W. Sample Rd., Margate, FL) received a `Record Documents` deliverable with status `Waiting` and blank due dates. Joseph Omole's email said the final invoice and record documents request was expected before mid-next week; it did not set a delivery deadline. The update was verified after saving, with all existing records preserved. Treat this as an example, not a default project or deadline for future requests.
