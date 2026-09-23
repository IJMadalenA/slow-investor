"""Contratos de extracción inmutables (Fase D1).

Todo frozen: los objetos validados no admiten mutación. Las correcciones se
expresan con model_copy(update=...), jamás con asignación.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

FROZEN = ConfigDict(frozen=True)


class SupplierOut(BaseModel):
    model_config = FROZEN

    name: str = Field(min_length=1)
    material_or_service: str = ""
    evidence: str = ""
    confidence: float = Field(ge=0, le=1)


class CustomerOut(BaseModel):
    model_config = FROZEN

    name: str = Field(min_length=1)
    concentration_pct: float | None = None
    evidence: str = ""
    confidence: float = Field(ge=0, le=1)


class RiskOut(BaseModel):
    model_config = FROZEN

    category: Literal["geopolitical", "supply_chain", "concentration", "regulatory", "other"]
    summary: str = Field(min_length=1)
    severity: Literal["low", "medium", "high"] = "medium"
    evidence: str = ""


class BusinessAnalysis(BaseModel):
    model_config = FROZEN

    suppliers: list[SupplierOut] = []
    customers: list[CustomerOut] = []


class RiskAnalysis(BaseModel):
    model_config = FROZEN

    risks: list[RiskOut] = []


class VerdictAnalysis(BaseModel):
    model_config = FROZEN

    strategic_verdict: Literal["HIDDEN BUY", "CONTRARIAN SELL", "HOLD", "FRAGILE ALERT"]
    verdict_rationale: str = Field(min_length=1)


class CustomerDependency(BaseModel):
    model_config = FROZEN

    name: str
    concentration_pct: float | None = None
    evidence: str = ""


class SupplierDependency(BaseModel):
    model_config = FROZEN

    name: str
    bottleneck: str | None = None
    evidence: str = ""


class LegalRisk(BaseModel):
    model_config = FROZEN

    description: str = Field(
        description=(
            "Brief description of an ACTIVE litigation, lawsuit or federal "
            "investigation mentioned in Item 3. Never a hypothetical risk."
        )
    )
    severity: Literal["low", "medium", "high"] = Field(
        default="low",
        description="Materiality of the active proceeding, not its probability.",
    )


class RiskExtraction(BaseModel):
    model_config = FROZEN

    customers: list[CustomerDependency] = Field(default_factory=list)
    suppliers: list[SupplierDependency] = Field(default_factory=list)
    legal_risks: list[LegalRisk] = Field(
        default_factory=list,
        description=(
            "ONLY extract active, ongoing litigation, lawsuits, or federal "
            "investigations specifically mentioned in Item 3. DO NOT include "
            "hypothetical risks, boilerplate warnings, or general operational "
            "threats from Item 1A. If there are no active major lawsuits, "
            "return an empty list [] without hesitation."
        ),
    )
