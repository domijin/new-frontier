# New Frontier

New Frontier is an autonomous participant for Space Race-compatible servers. Its
inputs are the participant-facing rules, schema, event metadata and team API.
The local model expresses observations and hypotheses as separate records.
The agent saves a prediction before submitting the action it will use to test it.

## Run a private rehearsal

Register through your match's participant page and put the issued team token
in `NEW_FRONTIER_TOKEN`. Set `NEW_FRONTIER_BASE_URL` to that same server.
To run directly in a Python 3.11+ environment:

```sh
python -m pip install -e .
nf-agent --output run/agent
```

The Docker build uses `runner/Dockerfile`. Deploy it as a nonroot participant
on the match-specific network with an empty writable scratch mount. Inject
the participant's API token at runtime. Keep the server's checkout, credentials
and state volume outside that container.

The current exercise learns the cash cost of a small metals purchase and predicts
the cost of a second purchase. Both use the same submission writer. It reads
execution receipts from the company stream and reconciles them to cash and NEV.
The local model and strategy modules also provide primitives for replay and
scenario evaluation. The two-trade exercise is an integration and calibration
question. Its outcome does not estimate the company's competitive placing.

The checked-in bootstrap journal and parameter store record facts from public
documents and public endpoints. Raw authenticated responses and match-specific
prediction records belong in `run/`.
