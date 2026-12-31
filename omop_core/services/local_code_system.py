"""The FHIR coding system HealthKey-minted concepts are emitted under.

The synthetic generator writes it and the FHIR uploader reads it; keeping one
constant means changing the URL cannot silently stop an imported count from
reaching the reader (#3076).
"""
LOCAL_CODE_SYSTEM = 'https://healthkey.ai/fhir/CodeSystem/local'
