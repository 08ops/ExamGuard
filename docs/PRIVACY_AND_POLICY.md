# Privacy and policy checklist

Automated monitoring of students is lawful and accepted only when it is transparent, proportionate,
and every decision is made by a person. Agree on the points below with the exams office, the data
protection officer and student representatives **before** the first live exam. This is a practical
checklist, not legal advice.

## Legal basis and notice

- [ ] Confirm the lawful basis under your national data-protection law (for example the Data
      Protection Act or NDPA in your country, or GDPR if you are in Europe). Exam integrity is usually
      a legitimate institutional purpose, but you must still document it.
- [ ] If the law requires a data-protection impact assessment for systematic monitoring, complete
      one. Most data-protection laws do.
- [ ] Put the monitoring in the exam regulations and the student handbook.
- [ ] Put signs at every exam-room door: cameras are analysed automatically during exams, flagged
      moments are kept for review, and who to contact.
- [ ] Announce it in the pre-exam instructions read by invigilators.

## What the system does and does not do

- It analyses video **only during scheduled exam windows**, only in rooms with an exam.
- It keeps **only short clips of flagged moments**. Continuous recording, if any, is your normal CCTV's
  job and policy.
- It does **not** recognise faces or identify students. Seats are numbers, and staff match them to the
  seating plan.
- Flags are **not findings**. They are pointers to moments a person should look at.

## Human decision on every flag

- [ ] Only trained invigilators / exam officers review flags (dashboard role *reviewer*).
- [ ] A **confirmed** flag means "worth following up under the regulations". The outcome comes from
      the normal malpractice procedure: the invigilator's own report, the student's account, and a panel.
- [ ] Never sanction a student on a flag alone. Movement can have innocent causes: disability, a
      medical condition, a tic, stretching, asking the invigilator for paper.
- [ ] Students with approved accommodations (separate room, rest breaks, assistive devices) should be
      known to reviewers. Consider disabling the camera or raising thresholds for such rooms.

## Access, retention and rights

- [ ] Limit dashboard accounts to people who need them; remove leavers. Every sign-in, report view,
      export and review action is in the **Audit log**.
- [ ] Retention: clips are deleted automatically after `RETENTION_DAYS_UNCONFIRMED` (default 30)
      or `RETENTION_DAYS_CONFIRMED` (default 365) days. Set these to match your regulations and
      appeal deadlines.
- [ ] Students must be able to see the clip used in their case and respond to it, and to make a
      subject-access request.
- [ ] Do not share clips outside the malpractice process (no social media, no "examples" in lectures).

## Security

- [ ] HTTPS only (built in with Caddy), strong admin password, change the bootstrap password.
- [ ] View-only camera accounts; camera passwords only on the edge box.
- [ ] Keep the edge box physically secured and its OS updated; keep the cloud VM updated.
- [ ] Back up the database (events, reviews, audit log) according to your IT policy.

## Review after the first exam period

- [ ] How many flags per exam, how many confirmed, how long reviewing took.
- [ ] Any complaints or patterns of false flags (seats near windows, a particular camera)? Retune.
- [ ] Report the figures to the exams committee and student representatives.
