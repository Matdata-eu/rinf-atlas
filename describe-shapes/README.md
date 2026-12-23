# Describe shapes

The shapes of [RINF Describe](https://github.com/Matdata-eu/rinf-describe) (its `shapes/`
folder, MIT), copied as they are. The worker installs them in TripleTrail beside the facet
shapes of `../shapes/`, so the "Full describe" pages (`/tt/{env}/describe?iri=…`) show
RINF Describe's groups, tabs, key figures and widgets: the route diagram, the summaries over
the tracks, the along-the-line strip, the gradient profile, the RINF parameter index and the
others TripleTrail draws (see TripleTrail's docs/server.md, "Describe pages"). The facet
shapes are then hidden from the describe pages (`import-atlas --hidden-from describe`); the
map, its facets and the OGC API do not change (these shapes are hidden from the map).

Copied from rinf-describe commit `bd94e1d` (2026-12-09). To update, copy the `.ttl` files of
a newer rinf-describe over these; the worker reinstalls the shape set on its next poll.
`ATLAS_DESCRIBE_SHAPES=none` leaves them out (the describe pages then show the facets).
