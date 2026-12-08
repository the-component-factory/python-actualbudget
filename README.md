# Python: Actual Budget

[![GitHub Release][releases-shield]][releases]
[![Python Versions][python-versions-shield]][pypi]
![Project Stage][project-stage-shield]
![Project Maintenance][maintenance-shield]
[![License][license-shield]](LICENSE.md)

[![Build Status][build-shield]][build]
[![Code Coverage][codecov-shield]][codecov]

Asynchronous Python client for [Actual Budget](https://actualbudget.org), the local-first personal finance app.

## About

This package reads the accounts and the budget of an Actual budget file.

Actual has no REST API for budget data. The server stores the budget file and the changes that the clients make to it. This package downloads the budget file into an in-memory SQLite database and applies the changes, the same way as the Actual clients. It then computes the account balances and the category budgets with the formulas of Actual.

The package uses a budget API key, which needs Actual 26.12.0 or newer. To make an API key, open Actual, go to **Settings** > **Security** > **API keys**, and create a key for the budget. Encrypted budgets also need the encryption password.

The package only reads. It never sends changes to the server.

## Installation

```bash
pip install aioactualbudget
```

## Usage

```python
import asyncio
from datetime import date

from aioactualbudget import ActualBudgetClient


async def main() -> None:
    async with ActualBudgetClient(
        "http://192.168.1.2:5006", "actual_api-key"
    ) as client:
        print(await client.get_info())

        files = await client.get_budget_files()
        budget = await client.download_budget(files[0].file_id)

        # Get the changes that the Actual clients made since the download.
        await client.sync_budget(budget)

        month = await budget.get_month(date.today())
        for account in month.accounts.values():
            print(account.name, account.balance)
        for category in month.categories.values():
            print(category.name, category.budgeted, category.spent, category.balance)

        budget.close()


asyncio.run(main())
```

## Changelog & Releases

This repository keeps a change log using [GitHub's releases][releases]
functionality. The format of the log is based on
[Keep a Changelog][keepchangelog].

Releases are based on [Semantic Versioning][semver], and use the format
of `MAJOR.MINOR.PATCH`. In a nutshell, the version will be incremented
based on the following:

- `MAJOR`: Incompatible or major changes.
- `MINOR`: Backwards-compatible new features and enhancements.
- `PATCH`: Backwards-compatible bugfixes and package updates.

## Contributing

This is an active open-source project. We are always open to people who want to
use the code or contribute to it.

We've set up a separate document for our
[contribution guidelines](.github/CONTRIBUTING.md).

Thank you for being involved! :heart_eyes:

## Setting up development environment

This Python project is fully managed using the [uv][uv] dependency manager. But also relies on the use of NodeJS for certain checks during development.

You need at least:

- Python 3.13+
- [uv][uv-install]
- NodeJS 12+ (including NPM)

To install all packages, including all development requirements:

```bash
npm install
uv sync --all-groups
```

As this repository uses the [prek][prek] framework, all changes
are linted and tested with each commit. You can run all checks and tests
manually, using the following command:

```bash
uv run prek run --all-files
```

To run just the Python tests:

```bash
uv run pytest
```

## Authors & contributors

The content is by [Joost Lekkerkerker][joostlek].

For a full list of all authors and contributors,
check [the contributor's page][contributors].

## License

MIT License

Copyright (c) 2026 Joost Lekkerkerker

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.

[build-shield]: https://github.com/the-component-factory/python-actualbudget/actions/workflows/tests.yaml/badge.svg
[build]: https://github.com/the-component-factory/python-actualbudget/actions
[codecov-shield]: https://codecov.io/gh/the-component-factory/python-actualbudget/branch/master/graph/badge.svg
[codecov]: https://codecov.io/gh/the-component-factory/python-actualbudget
[commits-shield]: https://img.shields.io/github/commit-activity/y/the-component-factory/python-actualbudget.svg
[commits]: https://github.com/the-component-factory/python-actualbudget/commits/master
[contributors]: https://github.com/the-component-factory/python-actualbudget/graphs/contributors
[joostlek]: https://github.com/joostlek
[keepchangelog]: http://keepachangelog.com/en/1.0.0/
[license-shield]: https://img.shields.io/github/license/the-component-factory/python-actualbudget.svg
[maintenance-shield]: https://img.shields.io/maintenance/yes/2026.svg
[poetry-install]: https://python-poetry.org/docs/#installation
[poetry]: https://python-poetry.org
[prek]: https://prek.j178.dev/
[uv]: https://docs.astral.sh/uv/
[uv-install]: https://docs.astral.sh/uv/getting-started/installation/
[project-stage-shield]: https://img.shields.io/badge/project%20stage-stable-green.svg
[python-versions-shield]: https://img.shields.io/pypi/pyversions/aioactualbudget
[releases-shield]: https://img.shields.io/github/release/the-component-factory/python-actualbudget.svg
[releases]: https://github.com/the-component-factory/python-actualbudget/releases
[semver]: http://semver.org/spec/v2.0.0.html
[pypi]: https://pypi.org/project/aioactualbudget/
