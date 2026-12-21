"""The two places where the graph asks a language model. Everything else is code.

  estimate  : a dish with no sales history. The model names a SIMILAR dish and proposes the portions.
  purchase  : for every ingredient to buy, which supplier (or an allowed replacement) and why.

The model answers in a fixed structure (Pydantic). It never counts: it gets numbers from code
and returns choices; code turns choices into quantities (planning.py) and checks the rules (service.py).
Models is a small interface so tests can play a script instead of a model.
"""

import json
import os
from typing import Protocol

from dotenv import load_dotenv
from langchain_openai import ChatOpenAI
from pydantic import BaseModel, Field

load_dotenv()


class Estimate(BaseModel):
    analog_dish: str = Field(description="The name of ONE dish from the list of dishes with sales history that is most similar")
    portions: int = Field(description="Expected portions for the week. The directive says 70 % of the similar dish's average")
    reason: str = Field(description="One or two sentences in Czech: why this dish is similar and how you got the number")


class Choice(BaseModel):
    ingredient: str = Field(description="The ingredient that will be BOUGHT, exactly as in the shopping list or the replacements")
    supplier: str = Field(description="The supplier that sells it, exactly as in the offers")
    replaces: str | None = Field(default=None, description="Only when buying a replacement: the shopping-list ingredient it replaces")
    reason: str = Field(description="One sentence in Czech for the chef: why this supplier (price, minimum order, delivery). "
                                    "Quote a document as (docs/... > section) if you relied on one")


class PurchasePlan(BaseModel):
    choices: list[Choice] = Field(description="Exactly one choice for EVERY ingredient in the shopping list")


class Models(Protocol):
    async def estimate(self, dish: dict, candidates: list[dict], passages: list[dict], problems: list[str]) -> Estimate: ...
    async def purchase(self, shopping: list[dict], passages: list[dict], problems: list[str]) -> PurchasePlan: ...


def _passages(passages: list[dict]) -> str:
    return "\n".join(f"[{p['citation']}]\n{p['text']}" for p in passages) or "(no documents found)"


def _problems(problems: list[str]) -> str:
    return "" if not problems else ("\n\nYOUR EARLIER ANSWER WAS REJECTED. Fix every problem:\n- " + "\n- ".join(problems))


class LlmModels:
    """The real thing: a chat model asked for by ALIAS from the AI gateway."""

    def __init__(self, alias: str | None = None, timeout: float = 240.0):
        llm = ChatOpenAI(
            model=alias or os.environ.get("CHAT_ALIAS", "restaurant-chat"),
            base_url=os.environ.get("LITELLM_BASE_URL", "http://localhost:24000/v1"),
            api_key=os.environ.get("LITELLM_API_KEY", ""),
            temperature=0, max_tokens=8192,
            timeout=timeout, max_retries=1,   # a dropped connection must fail, not hang
        )
        self._estimate = llm.with_structured_output(Estimate, method="function_calling")
        self._purchase = llm.with_structured_output(PurchasePlan, method="function_calling")

    async def estimate(self, dish, candidates, passages, problems) -> Estimate:
        recipe = ", ".join(f"{r['ingredient']} {r['qty_per_portion']} {r['unit']}" for r in dish["recipe"])
        known = "\n".join(f"- {c['dish']}: average {c['average']} portions/week" for c in candidates)
        return await self._estimate.ainvoke([
            ("system", "You help the chef of the Czech restaurant Vinohradské dobroty plan the weekly order. "
                       "A dish on next week's menu was never cooked before, so there are no sales. Name the most similar "
                       "dish from the list below and estimate the portions, following the directive. Answer in the given structure."),
            ("user", f"New dish: {dish['dish']}\nRecipe per portion: {recipe}\n\nDishes with sales history:\n{known}\n\n"
                     f"Directive and documents:\n{_passages(passages)}{_problems(problems)}")])

    async def purchase(self, shopping, passages, problems) -> PurchasePlan:
        return await self._purchase.ainvoke([
            ("system", "You are the buyer of the Czech restaurant Vinohradské dobroty. For EVERY ingredient on the shopping "
                       "list choose exactly one supplier from its offers. Rules: (1) every supplier you use must reach its "
                       "minimum order in total - 'cost_if_bought' shows what each choice costs, add them up per supplier; "
                       "(2) prefer the cheaper offer unless delivery days, lead time or the minimum order speak against it; "
                       "(3) buy a replacement only if it is listed as allowed in 'replacements', and then set 'replaces'. "
                       "You never compute quantities, the code does. Write every reason in Czech."),
            ("user", f"Shopping list with offers (JSON):\n{json.dumps(shopping, ensure_ascii=False, indent=1)}\n\n"
                     f"Documents:\n{_passages(passages)}{_problems(problems)}")])
