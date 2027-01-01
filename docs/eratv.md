# ERATV vehicle types

RINF Atlas can load the vehicle types of ERATV, the European register of authorised
types of vehicles (<https://eratv.era.europa.eu/>), and convert them to RDF with the
ERA ontology, so the vehicle check can start from an authorised type instead of
characteristics typed by hand.

## In the vehicle check

The vehicle check panel has a **From ERATV** block. Enter a Type ID
(`11-256-0001-3-002-001`) or paste the link to the type's ERATV page and choose
**Load**. RINF Atlas fetches that one type, converts it and shows its name, category,
how much of it converted, its configurations and its authorisations. **Add** turns
each chosen configuration into a vehicle profile you can check and edit:

- A configuration ("1435mm / AC 15kV-16.7Hz / PZB 90") takes its own gauge, energy
  supply system and class B system, the values ERATV gives for it or for one of its
  parts ("AC 15kV-16.7Hz"), and the values of the whole type.
- When at least one configuration names a class B system, a configuration that names none
  (ETCS only) gets none. When no configuration names one, the type's class B systems go to
  every profile.
- A train protection value that could not be converted (the ETCS level is often a regulation
  instead of a level) is named in the panel and in the profile's note, to fill in by hand.
- The maximum speed is the maximum design speed (4.1.2.1) when ERATV gives no speed per
  cant deficiency: the one given for the configuration, else the one of the whole type. When
  ERATV gives neither, the panel says that it is not filled in.
- Authorisations, areas of use and restrictions are shown for information only. They
  are not part of the check.
- The profile's note names the Type ID, the configuration, the date and the link.

How a lookup works:

- The API never contacts ERATV. It queues the lookup (an `atlas:EratvRequest` record) and the worker
  does it: the type's page, then its XML export, in a new session (two requests). A
  type already stored answers at once; **Fetch again** fetches it anew (at most once an
  hour).
- At most `ATLAS_ERATV_LOOKUPS_PER_HOUR` (30) fetches an hour across all users.
- If ERATV shows its CAPTCHA, the lookup stops (RINF Atlas never answers it) and
  lookups pause for an hour. The panel then links to the type's ERATV page: download
  the XML export there and choose **Upload XML…**. An upload needs no request to
  ERATV, and works with `ATLAS_ERATV_LOOKUP=0` too. Drafts and cancelled records are
  refused.
- If ERATV does not answer, lookups pause for 15 minutes. During a pause every lookup is refused at
  once, for everybody, and the message says in how many minutes to try again.
- An uploaded file is not trusted, since anyone can send one. It never replaces a type
  fetched from ERATV or imported by the operator, it is not listed, and a later lookup
  of the same Type ID fetches the type from ERATV instead of answering with the upload.
  A file with a document type declaration is refused: ERATV's exports have none.

API: `POST /api/eratv/types/{Type ID}/fetch[?refresh=true]`, `POST
/api/eratv/upload?filename=` (the XML as the body), `GET /api/eratv/requests/{id}`,
`GET /api/eratv/types/{Type ID}` (summary, Turtle, values not converted) and `GET
/api/eratv/types?q=` (stored types).

## Getting the data

ERATV has no API, SPARQL endpoint or bulk download. Its web application exports one
type at a time as XML. Besides the lookups above, the operator can import those files.

### Import XML files (no request to ERATV)

```sh
docker compose exec worker atlas eratv import /data/eratv-xml/            # a folder
docker compose exec worker atlas eratv import VehicleType_11-256-0001-3-002-001_PUBLISHED.xml
```

This works with files downloaded by hand from a type's page in ERATV ("XML") or a
bulk export ERA provides. Files whose name ends in `_DRAFT.xml` or `_CANCELLED.xml`
are skipped.

### No bulk harvest

1.x could harvest every type from ERATV's web application (`ATLAS_ERATV=1`, only with
ERA's agreement). ERATV answers that with a CAPTCHA after a few pages, so 2.0 dropped it;
the lookups of single types stay. Contact data of the manufacturer and the authorisation
holder (address, e-mail, phone) is dropped while reading: it is not in the Turtle, the
summary or the API. Only organisation names are kept. The XML itself is stored as ERATV
exported it, so it still holds that contact data.

`atlas eratv status` shows what is stored.

## Storage

The types and the lookups are records in TripleTrail's `atlas` dataset
([store2.py](../worker/atlas/eratv/store2.py)):

| Record | |
|---|---|
| `atlas:EratvType` | one per published Type ID: the XML as exported (base64), the Turtle, a summary (configurations, authorisations, restrictions), the values that did not map, coverage, and the source (`eratv`, `import` or `upload`) |
| `atlas:EratvRequest` | one per lookup a user asked for, with its status; its id is a string |

## Conversion to RDF

The mapping comes from the ERA ontology itself. About 115 properties carry
`era:eratvIndex`, the ERATV parameter number, together with their range, unit and
SKOS concept scheme. The values are looked up in ERA's SKOS lists by label. Both the
ontology and the lists are already in every environment's dataset (the vocabulary
graphs); the worker reads the mapping from the first environment over SPARQL every hour
(`atlas eratv vocab` does it now), so the conversion needs no extra download. A concept that RINF also uses
wins over an ERATV-only concept with the same label, so a vehicle and a track
compare on the same IRI.

The model and IRIs follow ERA's example
(`era-kg/examples/evr/era-evr-eratv-sample.ttl` in the era-ontology repository):

```
eratv:{Type ID}  a era:VehicleType                      (http://data.europa.eu/949/vehicleTypes/…)
  era:vehicleTypeNumber "11-256-0001-3" ; era:includedVersionsVariant "002-001" ;
  era:previousVehicleType eratv:11-256-0001-3-001-001 ;
  era:maximumDesignSpeed 80 ; era:wheelSetGauge … ; era:protectionLegacySystem … ;
  era:configDependentParameter era-vtcps:cps-{Type ID}-{configuration} .
era-vtcps:…  a era:VehicleTypeConfigParameterSet ;
  era:hasVehicleTypeConfiguration era-vtconfig:cfg-{configuration} ;
  era:minimumContactWireHeight 4.6 ; era:maximumContactWireHeight 6.2 ; …
era-vtconfig:…  a era:VehicleTypeConfiguration ;
  era:forWheelSetGauge … ; era:forEnergySupplySystem … ; era:forOnBoardClassB … .
era-vtap:…  a era:VehicleTypeAuthorisationApplication ;
  vpa:constitutedBy era-vtacs:… ;            # era:VehicleTypeAuthorisationCase
  vpa:requestFor   era-vta:… .               # era:VehicleTypeAuthorisation
```

- There is one `era:VehicleType` per published Type ID, so each version and variant
  is its own type.
- A value that ERATV gives for one configuration ("1435mm / AC 15kV-16.7Hz / ATC v2")
  or one energy supply system ("AC 15kV-16.7Hz") goes to that configuration's
  parameter set. Every other value goes to the vehicle type.
- Authorisations: `era:areaOfUse` and `era:authorisingMemberState` (left out for an
  EU authorisation that lists several countries), plus `era:nonCodedRestrictions`.
  The authorisation status, validity, holder name, authorisation document reference
  (EIN) and coded restrictions use `atlas:` properties. Coded restrictions are
  `era:VehicleTypeAuthorisationRestriction` nodes with `atlas:restrictionCode` and
  `atlas:restrictionValue`, and for 1.1 also `atlas:minimumCurveRadius`, the highest
  figure when several are given ("100 m in depot / 150 m for revenue service" gives
  150).
- A value that maps to no property, or to no concept with that label, is **not
  guessed**. It is listed with the type's unmapped values, with the reason, and counted in
  `coverage`. Examples are the permissible payload per line category, which is not
  converted yet, and pantograph heads such as "1950 sc DE and AT".
