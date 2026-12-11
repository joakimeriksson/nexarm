# How this repository is worked

Process card for people and coding agents. The arm itself is described in
[NEXARM.md](NEXARM.md).

## Changes

- Every change goes on a branch and through a pull request. Nobody pushes to
  `main`; `main` is protected (pull request required, no force-push, no
  deletion, conversations resolved before merge).
- One topic per pull request; say what changed and how it was checked.
- A pull request is reviewed before it is merged: by a collaborator, or,
  while there is none, by a fresh agent session with no authoring context,
  reading the exact head of the pull request.
- The person who opened the pull request merges it, after the review.

## Content

- No secrets, tokens, Wi-Fi details, hostnames, IP addresses, local folder
  paths or personal setup notes. Keep those in `*.local.md` (ignored by git).
- Protocol facts (bytes, commands, registers) link their source: Hiwonder's
  docs or their open-source code. Mark anything measured on our own arm as
  such, with the firmware version.
- Code that moves the arm starts slow (low speed, low acceleration) and has
  a way to release torque.

## Agents

- Work on a branch, open a pull request, never merge your own work and never
  push to `main`.
- Do not send commands to a connected arm unless the person asked for it in
  this session.
