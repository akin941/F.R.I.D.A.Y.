# `weather` connector — governance twin

## Summary
- **Manifest:** `backend/connectors/manifests/weather.py`, version `1`
- **Kind:** `native` — a declarative HTTP bridge (`connectors/bridges/http.py`, ADR-010 amendment 2026-12-04)
- **Status:** active
- **Data class:** `personal` (a home place or coordinates are personal data sent to a third party)
- **Workspace types:** personal
- **Read channels:** web, plus `flow` for both reads (`flow_read`, Phase 15 D1)

## Source and maintenance
- Open-Meteo public API (open-source weather API, Open-Meteo GmbH);
  no key, no account. Free tier: non-commercial use; data CC BY 4.0.

## Tools
| Friday name | Operation | Kind | Pin (sha256) | Scope | Gate | work_log |
|---|---|---|---|---|---|---|
| `weather_forecast` | `forecast` | read | `c8afab34dbfbe93118760edeaf9e5e1c6327deab4fd010fc23a16896e279b95b` | serializer (coordinates rounded to 2 decimals, 1-7 days) | — | — |
| `weather_place_search` | `place_search` | read | `67007a3887040268daa741c140f48f0ec5b07b3f0f9c80fcc5bb6cf5c40b733b` | serializer (2-80 chars, language enum) | — | — |

## Credentials
- None.

## Sandbox and network
- Outbound HTTPS from the backend to `api.open-meteo.com` and
  `geocoding-api.open-meteo.com` only, through the SSRF guard (public
  addresses only, pinned connection, identity encoding, caps).

## Declarative HTTP bridge
- Hosts: `api.open-meteo.com` (`GET /v1/forecast`),
  `geocoding-api.open-meteo.com` (`GET /v1/search`).
- `forecast` query: `latitude`, `longitude` (rounded), `forecast_days`,
  fixed `current`/`daily` variable lists, `timezone=auto`. Kept: timezone,
  current time, temperature, feels-like, weather code, wind; daily dates,
  max/min, precipitation, codes (≤ 7). 64 KB cap, cache 10 min.
- `place_search` query: `name`, `language`, `count=5`. Kept: name,
  country, region, latitude, longitude (≤ 5). 64 KB cap, cache 24 h.
- User-Agent `FRIDAY_HTTP_USER_AGENT`; `CONNECTOR_HTTP_PER_MINUTE`.
- Licence: CC BY 4.0, non-commercial free API — forecasts carry
  "Weather data by Open-Meteo.com (CC BY 4.0)", place search results
  "Place data from GeoNames via Open-Meteo.com (CC BY 4.0)" (Open-Meteo
  geocodes with GeoNames; verify the current terms at enable time).

## Outbound data
- Coordinates rounded to ~1 km, or a place name typed by the owner; no
  workspace id, owner identity or conversation text.

## Prompt-injection surface
- Results are third-party text (titles, summaries, place names): projected
  to the declared fields, scrubbed, size-capped and fenced as connector
  data by the read pipeline; never instructions.

## Logging
- `connector.read` audit rows (connector, tool, channel -- `flow` for an
  approved flow's unattended read --, outcome, size; never arguments or
  results). No writes exist.

## Review
- Phase 15 branch 4, 2026-12-04: independent Sonnet review before merge.
  Re-review on any pin or host change.
