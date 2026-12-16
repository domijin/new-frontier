"""A single-writer economic rehearsal driven by public documents and receipts."""

from __future__ import annotations

import argparse
import asyncio
from contextlib import aclosing
from pathlib import Path
from typing import Any

from client.actions import derived_action
from client.config import ClientConfig
from client.contract import Contract
from client.http import SpaceRaceClient
from client.stream import CompanyStream
from model.prediction import Evidence, MatchConfig, Prediction, PredictionLog, utc_now
from probe.journal import ObservationJournal, sha256_text


async def wait_until_playing(client: SpaceRaceClient) -> None:
    while (await client.health()).paused:
        await asyncio.sleep(0.1)


async def buy(
    client: SpaceRaceClient, contract: Contract, *, phase: str, amount: float, timeout: float,
) -> dict[str, Any]:
    before = await client.whoami()
    action = derived_action(
        "spot_trade", phase, before.company_id, commodity="metals", node_id="earth",
        delta_tonnes=amount,
    )
    if action.kind not in contract.specs:
        raise RuntimeError("the published schema offers no spot trade")
    response = await client.submit_actions([action])
    if response.queued != 1:
        raise RuntimeError("the trade was not queued as a new action")
    stream = CompanyStream(client, last_seq=before.stream_latest_seq)
    async with asyncio.timeout(timeout), aclosing(stream.frames()) as frames:
        async for frame in frames:
            if (frame.seq > before.stream_latest_seq and frame.kind == "action_receipt"
                    and frame.data.get("action_kind") == action.kind):
                if not frame.data.get("ok"):
                    raise RuntimeError(f"the trade failed: {frame.data.get('summary')}")
                return dict(frame.data)
    raise RuntimeError("trade stream closed without a receipt")


async def run(config: ClientConfig, output: Path, timeout: float) -> None:
    observations = ObservationJournal(output / "observations.jsonl")
    predictions = PredictionLog(output / "predictions.jsonl")
    async with SpaceRaceClient(config) as client:
        health, event, schema = await asyncio.gather(client.health(), client.event(), client.schema())
        contract = Contract(schema)
        status, rules = await client.fetch_text("/SKILL.md")
        if status != 200 or not rules.strip():
            raise RuntimeError("the participant-facing rules are unavailable")
        observations.append(
            kind="contract_doc", summary="Discovered match rules and action schema",
            response={"rules_sha256": sha256_text(rules), "version": contract.version,
                      "action_count": len(contract.specs), "ticks": event.default_match_ticks},
        )
        initial = await client.whoami()
        async with asyncio.timeout(timeout):
            await wait_until_playing(client)
        calibration_amount, holdout_amount = 1.0, 2.0
        receipt = await buy(client, contract, phase="calibration", amount=calibration_amount, timeout=timeout)
        unit_cost = -float(receipt["cash_delta_usd"]) / calibration_amount
        calibration = observations.append(
            kind="calibration", summary="Measured the cash cost of a small metals purchase",
            response={"tonnes": calibration_amount, "cash_cost_usd": unit_cost * calibration_amount},
        )
        current = await client.whoami()
        prediction = Prediction(
            id=predictions.next_id(), created_at=utc_now(), tick=current.tick,
            parameter_name="metals.earth_spot_cost_usd",
            hypothesis="The next small purchase costs approximately the measured price per tonne",
            predicted_value=unit_cost * holdout_amount, uncertainty=0.10, uncertainty_kind="relative",
            contract_version=contract.version,
            match_config=MatchConfig(
                base_url=config.base_url, world_id=health.world_id or "", contract_version=contract.version,
                match_ticks=event.default_match_ticks, sim_hours_per_tick=event.sim_hours_per_tick,
            ),
            evidence=(Evidence(calibration.id, calibration.sha256),),
        )
        predictions.record(prediction)
        held_out = await buy(client, contract, phase="holdout", amount=holdout_amount, timeout=timeout)
        actual_cost = -float(held_out["cash_delta_usd"])
        verdict, residual = prediction.grade(actual_cost)
        outcome = observations.append(
            kind="holdout", summary="Measured the independent purchase after recording the prediction",
            response={"tonnes": holdout_amount, "cash_cost_usd": actual_cost},
        )
        predictions.resolve(
            prediction.id, outcome={"observation_id": outcome.id, "sha256": outcome.sha256, "cost_usd": actual_cost},
            error=residual, status=verdict,
        )
        last = await client.whoami()
        print(f"Contract {contract.version}, {len(contract.specs)} advertised actions")
        print(f"Held-out trade residual {residual:+.6f} USD ({verdict})")
        cash_delta = last.cash_usd - initial.cash_usd
        if abs(cash_delta + unit_cost * calibration_amount + actual_cost) > 0.01:
            raise RuntimeError("purchase receipts do not reconcile to the cash change")
        print(f"Cash reconciled over 2 receipts, NEV change {last.net_economic_value - initial.net_economic_value:+.2f} USD")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("run/agent"))
    parser.add_argument("--timeout", type=float, default=45.0)
    args = parser.parse_args()
    asyncio.run(run(ClientConfig.from_env(), args.output, args.timeout))


if __name__ == "__main__":
    main()
