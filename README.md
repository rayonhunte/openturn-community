# OpenTurn

**Queue tickets and appointments for a business with a waiting room, on a machine you own.**

[![License: AGPL-3.0](https://img.shields.io/badge/license-AGPL--3.0-174d40)](LICENSE) [![Latest version](https://img.shields.io/github/v/tag/rayonhunte/openturn-community?label=version&color=174d40)](https://github.com/rayonhunte/openturn-community/tags) [![Live demo](https://img.shields.io/badge/demo-try%20it-174d40)](https://openturn.hunteinvest.com)

![Five steps in OpenTurn: a customer picks a service, gets ticket OT-105 with an estimated wait, staff call it to Bay 02, the ticket says to go to Bay 02, and the waiting-room screen shows the same.](docs/images/openturn-tour.gif)

Customers take a ticket or book a time, staff call them to a bay, and a screen in the room shows who is next. Walk-ins and bookings share one set of bays, so neither can promise time the other already used. It suits repair shops, barbers, service counters and anywhere else people wait their turn.

**[Try the live demo](https://openturn.hunteinvest.com)** · **[Install it](#run-it-for-your-business)** · **[Ways to help](CONTRIBUTING.md#ways-to-help)**

> **Work in progress.** This is an early release, numbered below 1.0. It has been installed and used on a few machines, not many. Read [Supported systems](docs/self-hosting.md#supported-systems) for what has been tried and what has not, keep backups, and expect changes between releases.

| Staff desk | Waiting-room screen | Customer's ticket |
| --- | --- | --- |
| <img src="docs/images/staff-desk.png" width="360" alt="The staff desk: Bay 01 is serving ticket OT-101, and Bay 02 has called OT-105 with a Start service button."> | <img src="docs/images/waiting-room.png" width="360" alt="The waiting-room screen: OT-101 is in service at Bay 01, and OT-105 is asked to go to Bay 02."> | <img src="docs/images/phone-ticket.png" width="150" alt="A ticket on a phone: OT-105, called to bay, please go to Bay 02 now."> |

The pictures show the demo and its fictional bike shop.

## What it does

- Live queue and appointments with estimated waits, in your business's own time zone and hours
- Staff desk, a Team screen for accounts, and settings where an administrator adds, changes and removes services and bays
- Customer tickets that keep working on their phone, with optional email updates
- A public board that shows ticket numbers only, never names
- AI agents, if you let them: yours can tell you how long the wait is, or change services, hours and staff. [Connect one](#connect-an-ai-agent)
- Your business's own name and colour on staff and customer pages, with "Powered by OpenTurn" in small letters
- English pages and emails, with a draft Spanish translation and a file you can translate into other languages
- Administrators sign in with a password and an authenticator app

## What it does not do yet

- More than one business per install.
- Text message or WhatsApp updates.
- A logo of your own, or a full colour theme.

## Run it for your business

You need Linux, a Mac, or Windows with WSL 2, with Git, Docker 27 or newer and Docker Compose 2.30 or newer, and ports 80 and 443 free. No account with any outside service is needed.

```bash
git clone https://github.com/rayonhunte/openturn-community openturn
cd openturn/selfhost
./openturn install
```

It asks how people will reach it, starts everything, and prints a link to create your business. With a domain, customers can join from their own phones. Without one, it works on your own network.

**[Self-hosting guide](docs/self-hosting.md)**: what you need, staff accounts, email, backups and upgrades.

## Connect an AI agent

OpenTurn has its own MCP server, so an AI agent can answer "how long is the wait?" or close the shop early on Friday for you. It is off until you turn it on, and the demo does not have it.

1. Sign in as an administrator, open **Agents** and make a key. It only reads, unless you also let it change services, bays and hours, or staff accounts.
2. In your agent, add an MCP server over HTTP with the address shown on that page, `https://your-address/mcp`, and the header `Authorization: Bearer YOUR-KEY`. The agent has to reach that address and trust its certificate.

An agent never sees a customer's email address and cannot call or cancel a ticket. Its changes are listed on the same page, and cancelling the key stops it at once.

- **On a phone:** an assistant app can [sign in instead of using a key](docs/accounts.md#apps-that-sign-in). This has not been tried with a real phone app yet.
- **For the install itself:** an agent that can run commands can [set up OpenTurn and create your business](docs/agent-setup.md).

**[What an agent can and cannot do](docs/accounts.md#keys-for-ai-agents)**

## Try the demo first

[openturn.hunteinvest.com](https://openturn.hunteinvest.com) uses fictional data that is deleted after 48 hours. Do not enter real customer details.

Or run the same demo on your own Linux machine, with Python 3.12 or 3.13 and [Bun](https://bun.sh). From the `openturn` folder:

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install --only-binary=:all: -r requirements.lock.txt
bun install --frozen-lockfile --ignore-scripts
bun run build
./start.sh
```

Open http://127.0.0.1:4317, and stop it with `./stop.sh`. With Python 3.13, write `python3.13` in the first line. If that line fails on Debian or Ubuntu, install the matching `python3.12-venv` or `python3.13-venv` package first.

## More

- [Built-in accounts](docs/accounts.md) · [Security boundaries](docs/security-boundaries.md) · [HTTP API](docs/api.md)
- Built with Python, FastAPI, PostgreSQL, React and TypeScript
- [Ask for a feature, report a problem or help test](CONTRIBUTING.md). Outside code is not accepted at this time.
- [Report a security problem privately](SECURITY.md)

## Your customers' data

You run OpenTurn, so you are responsible for the customer data in it. HunteInvest receives none of it. The wording OpenTurn shows your customers about their data is a starting point, not legal advice: see [Your customers' data is your responsibility](docs/self-hosting.md#your-customers-data-is-your-responsibility).

## License

Copyright (C) 2026 Rayon Hunte. You may use, change and share OpenTurn under the [GNU AGPL-3.0](LICENSE), version 3 only. Keep the attribution in [NOTICE](NOTICE). If people use your modified version over a network, you must offer them its source code. The names and logos are covered by [TRADEMARKS.md](TRADEMARKS.md), and other people's software by [THIRD_PARTY.md](THIRD_PARTY.md).
