# Browser end-to-end test

One command runs the broker's whole flow from the client's workflow email (Steps 1–6) in a real browser, on a
throwaway database with fictional data:

```
.venv/Scripts/python.exe e2e/run.py          # Windows
.venv/bin/python e2e/run.py                  # Linux / macOS
```

Add `--keep` to leave the database `dealhack_e2e_demo` and `e2e/out/` in place afterwards.

## What it checks
1. **Step 1:** the broker creates a deal and attaches the financial statements on the same page. Status: Interview Generated.
2. **Step 2:** the broker edits the interview (Interview Edited), approves it, and presses SEND INTERVIEW TO CLIENT.
   The button turns green with "✓ SENT · time" (Interview Sent to Client).
3. **The client, signed out,** opens the link, answers and confirms every required question, and presses FINISH
   DOCUMENT. The agreed thank-you text appears.
4. **Financials:** the uploaded statements are read, the broker ticks Verified for each year, and the review is
   approved. The CIM starts by itself.
5. **Step 3:** the CIM is written (mock AI), rendered by LibreOffice and reviewed by the Principal Editor (CIM Ready for
   Review). The broker waives the major findings with a reason, checks that nothing critical is open, and presses APPROVE CIM.
6. **Step 4:** GENERATE LISTING CONTENT shows the AI draft, which must be anonymous with no blocking issue. APPROVE
   LISTING CONTENT reserves the next free email blast and sends the Listing Info for Admin.
7. **Step 5:** shows the reservation and the accepted email.
8. **Step 6:** RELAUNCH DEAL, then reworded copy (below 60% similar) is approved. The relaunch gets its own slot and a
   second package.
9. **After the browser run,** the saved emails are checked:
   - the client's link;
   - the admin package: sent to the admin and the owner with the broker in copy, the DOCX attached, the approved copy,
     the blast date, and links to Steps 2, 3 and 5;
   - the "(Relaunch)" package with the new copy.

The status pill is checked at each step. The run fails on any browser page error.

## Needs
- **PostgreSQL:** the development login (from the project's `.env`) must be allowed to create databases.
- **Node 20+,** with `npm install` done in `legacy_react_client`.
- **Google Chrome:** set `CHROME_PATH` if it is not in the default place.
- **LibreOffice,** for the CIM render: on `PATH`, or set `SOFFICE_PATH`.

## Safety
- **AI:** the mock provider only. External AI keys are blanked for the run, whatever `.env` says.
- **Email:** saved as files in `e2e/out/mail`. Nothing is sent. The app counts the saved file as "accepted" here only.
- **Data:** fictional accounts on `.example` addresses (`seed_demo --no-deals`) and a fictional deal. The password is
  random for each run and never printed.
- **Output:** screenshots go to `e2e/out/shots` and server logs to `e2e/out/logs`. All of `e2e/out/` is git-ignored.
- **CI:** not in CI yet. It needs Chrome and LibreOffice on the runner.
