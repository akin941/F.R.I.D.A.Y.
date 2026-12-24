# Requests: HTTP for Humans

Requests is an elegant and simple HTTP library for Python.

## Installation

To install Requests, simply run this command in your terminal of choice:

```console
$ python -m pip install requests
```

## Quickstart

Making a request with Requests is very simple. Begin by importing the module:

```python
>>> import requests
>>> r = requests.get('https://api.github.com/events')
```

### Authentication

Many web services require authentication. Pass your API token in a header,
never in the URL:

```bash
curl -H "Authorization: Bearer $GITHUB_TOKEN" https://api.github.com/user
```

See https://requests.readthedocs.io/en/latest/ for the full documentation.
