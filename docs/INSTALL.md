# Install Wrestling Tracker

[Back to Wrestling Tracker](../README.md)

Requires **Home Assistant 2026.10 or newer**. The tests run against 2026.10.4.

Wrestling Tracker is listed in the default catalog for Marketplace and HACS.

## Home Assistant 2026.11 and newer (Marketplace)

1. Go to **Settings → Marketplace** as a Home Assistant administrator.
2. Search for **Wrestling Tracker**.
3. Open **Wrestling Tracker** and select **Install**.
4. Follow the setup prompt. If it doesn't open, go to **Settings → Devices & services → Add integration**
   and search for **Wrestling Tracker**. Follow any restart prompt shown by Marketplace.

## Home Assistant 2026.10 (HACS)

1. Open **HACS** and search for **Wrestling Tracker**.
2. Download **Wrestling Tracker**, then restart Home Assistant.
3. **Settings → Devices & services → Add integration → Wrestling Tracker**.

## Custom repository fallback

If Wrestling Tracker doesn't appear in search, open it in Home Assistant using the button below and
confirm the custom repository prompt if it appears. Then follow the install and setup steps for your version above.

[![Open Wrestling Tracker in Home Assistant](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=power-geek-tech&repository=ha-wrestling-tracker&category=integration)

To enter the repository URL yourself, use `https://github.com/power-geek-tech/ha-wrestling-tracker`
and select **Integration** as the type.

- **Marketplace** · Go to **Settings → Marketplace → Add from link**.
- **HACS** · Go to **HACS → ⋮ → Custom repositories**.

## Manual

Copy `custom_components/wrestling_events` into your `config/custom_components/` folder, then
restart Home Assistant.

## Finish setup

[![Set up Wrestling Tracker in Home Assistant](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=wrestling_events)

Choose the promotions you follow. Leave the API key field empty to use the free TheSportsDB access. The first schedule load can take several minutes.

[Add the dashboard card](DASHBOARD.md) · [Configuration and troubleshooting](USAGE.md)
