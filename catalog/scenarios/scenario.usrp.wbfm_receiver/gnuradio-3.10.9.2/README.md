# scenario.usrp.wbfm_receiver

Hardware-free CI baseline for the WBFM processing shape. It intentionally replaces UHD input with a paced synthetic complex source.

Validation: `grcc -o <temporary-directory> simulation.grc`. This graph is an executable comparison artifact and is not an input to the phase-0 catalog validators.
