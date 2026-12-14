"""Run from the checkout with the editable ResearchPilot install."""

import asyncio
import json
from pathlib import Path

from researchpilot.eval import evaluate, markdown


async def main():
    directory = Path(__file__).resolve().parent
    result = await evaluate(root=directory.parent / ".local" / "eval")
    (directory / "results.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf8"
    )
    (directory / "results.md").write_text(markdown(result), encoding="utf8")
    print(result["version"], len(result["trials"]), "trials")


if __name__ == "__main__":
    asyncio.run(main())
