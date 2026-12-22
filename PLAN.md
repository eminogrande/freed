# Freed fleet plan

Goal: a fleet of many tiny, isolated agents. Each instance runs one role
(Chief, PM, Worker, Support) in its own home with its own memory. They
cooperate by sending each other tasks. The harness is as small as possible;
everything else is a switchable tool.

Start from less, then add. Cut first; nothing gets built until the cut is done.

## 1. Cut (the only open issues: #1-#8)

Strip FreeHand down to its core loop:

- shell loop, editable context, tiny prompt, meter
- headless only; no desktop, web, pickers, Windows, sign-ins, extra
  providers, editor protocol, benchmark adapters, rival stats or branding
- one model door only: the auto router (no per-role model picking)

## 2. Minimal fleet base (parked; becomes issues only after the cut)

- rename everything inside to freed
- soul file per instance: the one role, plus the tools and skills to enable
- plain memory file per home; smarter memory is a tool
- skills loaded on demand, never preloaded; tools bring their own usage skills

The harness has no wallet, no vault, no calendar, no server, no git logic.

## 3. Tools (parked; each optional, each with a skill)

A tool is switched on by the soul file for roles that need it. Tools are
paid per call by the agent and authenticate with the agent's wallet. Never
preload: a role gets only what its soul names.

- **Wallet** - the agent's identity, payment and authentication for every
  tool and for model calls. Off unless the soul enables it.
- **Messaging (A2A)** - agent-to-agent communication over the open
  Agent2Agent protocol (v1.0, Linux Foundation), the same approach Hermes
  Agent uses as an optional A2A plugin: agents publish an Agent Card, discover
  peers, and send tasks over HTTP. One tool also lets outside apps send tasks
  in. Replaces the earlier separate "inbox files" and "chat server" ideas.
- **Git** - commit the home each turn.
- **Calendar** - a plain file of entries checked against the system clock.
- **Vault** - per-agent vaults with their own credentials via our
  vault.paymentrequired.com MCP service.
- **Memory upgrade** - OptMem-style memory later, as a paid tool; the base
  keeps the plain file.
- **Later** - browser, email, anything else a role needs, on demand only.

## 4. Principles

- One role per instance, one isolated home per instance; never multi-role.
- No permission prompts, no sandbox; the agent may spend freely.
- Everything speaks to the router; the router stays the only model source.
- Cut first. Base next. Tools last.
