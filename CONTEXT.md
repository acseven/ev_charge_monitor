# CONTEXT: ubiquitous language

Use these terms in code, docs, issues and UI copy. Portuguese UI terms in brackets.

| Term | Meaning |
|---|---|
| **Vehicle** [Veículo] | A car that the integration monitors. One vehicle subentry, one device, one VehicleRuntime. |
| **Location** [Local] | A place where the vehicle charges: a HA zone plus a tariff. One location subentry, one device. |
| **Other location** [Outro / público] | The implicit location `other`: a session that starts outside all configured locations. |
| **Unknown location** [Desconhecido] | `unknown`: the tracker was missing or unavailable at session start. |
| **Tariff** [Tarifário] | Price rules for energy at a location: simple (one price, fixed or from an entity), bi-hourly or tri-hourly (a fixed price per ERSE period, daily or weekly cycle). |
| **New periods date** [Data dos novos períodos] | Local date when the grid operator switches the meter to the 2027 ERSE periods. Empty: the old periods. |
| **Session** [Sessão] | One charge: from detected start to detected end, with short pauses merged (merge gap). Has energy, cost, ΔSoC, location. |
| **Sample** | One read of the car entities (power, status, plug, SoC) at one time. Input of the detector. |
| **Detector** | Engine state machine that turns samples into session events: started, stopped, resumed, ended, discarded. |
| **Car energy** [Carro kWh] | Session energy as the car reports it (integrated power, or SoC fallback). |
| **Meter** [Contador] | A physical kWh meter at a location, read by hand. Location meter mode: `none` or `manual`. |
| **Meter reading** [Leitura] | One value of the meter at one time: `start`, `end` or `standalone`. |
| **Meter energy** [Contador kWh] | End reading − start reading of one session. |
| **To complete** [Por completar] | A session at a meter location with a missing start or end reading. |
| **Cross-check** [Verificação] | Comparison of meter energy with car energy, with thresholds (default 20 %). |
| **Verified** [Verificada] | Cross-check result inside the thresholds. |
| **Divergent** [Divergente] | Cross-check result outside the thresholds, or meter below car. |
| **Accepted** [Aceite] | A divergent session that the user accepted as correct. |
| **Implausible** [Implausível] | An imported session whose average power is above the import limit (default 22 kW at a location, 250 kW elsewhere). Stored, but not counted. |
| **Confirmed** [Confirmada] | An implausible session that the user accepted with `accept_session`. It counts, and is never marked implausible again. |
| **Losses** [Perdas] | (meter energy − car energy) / car energy. |
| **Meter swap** [Troca de contador] | A reading lower than the previous one, accepted because the meter changed. |
| **Source status** | Health of the car entities: `ok`, `no_power`, `no_status`, `no_tariff`. |
| **Export** | `export_meter_readings`: rows for one location and month, returned as a response (rows, TSV or Markdown). No file, no email. |
| **Copy** [Copiar] | Dashboard action that copies a table as TSV or Markdown. |
| **Contract** [Contrato] | A leasing or renting contract of a vehicle: start and end dates, a km limit, the odometer at the start, and optional prices per km. A section of the vehicle subentry. |
| **Contract year** [Ano de contrato] | One year of a contract, from an anniversary of its start date. A short last year has a prorated km limit. |
| **Km limit** [Limite de km] | The km a contract allows: per contract year (`annual`) or for the full contract (`total`). |
| **Excess km** [Km em excesso] | Forecast km above the km limit at the end of the period, at the 90-day pace. |
| **Pace** [Ritmo] | Km per day: over the last 90 days (90-day pace) or since the contract start (average pace). |

## Privacy

No VIN, plate, coordinates, IPs, hostnames, emails, personal names, real entity ids or zone
names, local paths or tokens in code, fixtures, docs, tests, diagnostics or exports. Use the
generic ids (`sensor.car_power`, `device_tracker.car`, `zone.office`,
`notify.mobile_app_<device>`). A **Location** stores a zone id; a **Session** stores a location
id, never coordinates. `tests/test_privacy.py` and the `privacy` CI workflow enforce this
(patterns in `scripts/privacy_scan.py`).
