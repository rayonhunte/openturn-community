# OpenTurn

A queue and appointment system you run yourself. Customers take a ticket or book a time, staff call them to a bay, and a screen in the room shows who is next. Walk-ins and bookings share one set of bays, so neither can promise time the other already used.

OpenTurn is made by [HunteInvest](https://openturn.hunteinvest.com/welcome) and licensed under the [GNU AGPL-3.0](LICENSE).

> **Work in progress.** This is an early release, numbered below 1.0. It has been installed and used on a few machines, not many. Read [Supported systems](docs/self-hosting.md#supported-systems) for what has been tried and what has not, keep backups, and expect changes between releases.

## Run it for your business

You need a machine with Docker. No account with any outside service is needed.

```bash
cd selfhost
./openturn install
```

It asks how people will reach it, starts everything, and prints a link to create your business. With a domain, customers can join from their own phones. Without one, it works on your own network.

**[Self-hosting guide](docs/self-hosting.md)**: what you need, staff accounts, email, backups and upgrades.

## Try the demo first

[openturn.hunteinvest.com](https://openturn.hunteinvest.com) uses fictional data that is deleted after 48 hours. Do not enter real customer details.

Or run the same demo on your own Linux machine, with Python 3.12 and [Bun](https://bun.sh):

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install --only-binary=:all: -r requirements.lock.txt
bun install --frozen-lockfile --ignore-scripts
bun run build
./start.sh
```

Open http://127.0.0.1:4317, and stop it with `./stop.sh`.

## What it does

- Live queue and appointments with estimated waits, in your business's own time zone and hours
- Staff desk, a Team screen for accounts, and settings where an administrator adds, changes and removes services and bays
- Customer tickets that keep working on their phone, with optional email updates
- A public board that shows ticket numbers only, never names
- Your business's own name and colour on staff and customer pages, with "Powered by OpenTurn" in small letters
- Administrators sign in with a password and an authenticator app

## What it does not do yet

- More than one business per install.
- Text message or WhatsApp updates.
- A logo of your own, or a full colour theme.

## More

- [Built-in accounts](docs/accounts.md) · [Security boundaries](docs/security-boundaries.md) · [HTTP API](docs/api.md)
- [Ask for a feature or report a problem](CONTRIBUTING.md). Outside code is not accepted at this time.
- [Report a security problem privately](SECURITY.md)

## Your customers' data

You run OpenTurn, so you are responsible for the customer data in it. HunteInvest receives none of it. The wording OpenTurn shows your customers about their data is a starting point, not legal advice: see [Your customers' data is your responsibility](docs/self-hosting.md#your-customers-data-is-your-responsibility).

## License

Copyright (C) 2026 Rayon Hunte. You may use, change and share OpenTurn under the [GNU AGPL-3.0](LICENSE), version 3 only. Keep the attribution in [NOTICE](NOTICE). If people use your modified version over a network, you must offer them its source code. The names and logos are covered by [TRADEMARKS.md](TRADEMARKS.md), and other people's software by [THIRD_PARTY.md](THIRD_PARTY.md).
