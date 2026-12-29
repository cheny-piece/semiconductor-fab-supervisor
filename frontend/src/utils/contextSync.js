/**
 * Resolve cross-specialist (YMS <-> FDC) target context using scenario catalog
 * `fdc_wafer_map` / `lot_id` / `wafer_id` bindings so Keep-Alive tabs stay
 * synchronized when switching via the top global context ribbon.
 */

function normUpper(val) {
  return String(val || "").trim().toUpperCase();
}

function normLower(val) {
  return String(val || "").trim().toLowerCase();
}

function buildScenarioSearchOrder(scenarios, selectedScenarioObj) {
  const list = Array.isArray(scenarios) ? scenarios : [];
  if (!selectedScenarioObj || !selectedScenarioObj.scenario_id) return list;
  return [
    selectedScenarioObj,
    ...list.filter((s) => s && s.scenario_id !== selectedScenarioObj.scenario_id),
  ];
}

export function resolveCrossSpecialistTarget({
  targetTab,
  activeContext = {},
  scenarios = [],
  selectedScenarioObj = null,
} = {}) {
  const ordered = buildScenarioSearchOrder(scenarios, selectedScenarioObj);
  const ctxLot = String(activeContext?.lotId || "").trim();
  const ctxWafer = String(activeContext?.waferId || "").trim();
  const ctxFdcWafer = String(activeContext?.fdcWaferId || "").trim();
  const ctxChamber = String(activeContext?.chamber || "").trim();

  if (targetTab === "fdc") {
    let matchedScen = null;
    if (ctxLot) {
      matchedScen = ordered.find((s) => normUpper(s?.lot_id) === normUpper(ctxLot)) || null;
    }
    if (!matchedScen && ctxWafer) {
      matchedScen = ordered.find((s) => normLower(s?.wafer_id) === normLower(ctxWafer)) || null;
    }
    if (!matchedScen && activeContext?.matchesIncident !== false && selectedScenarioObj) {
      matchedScen = selectedScenarioObj;
    }

    const fdcMap = (matchedScen && matchedScen.fdc_wafer_map) || {};
    const mapEntries = Object.entries(fdcMap);

    let resolvedChamber = ctxChamber;
    if (resolvedChamber && !Object.prototype.hasOwnProperty.call(fdcMap, resolvedChamber)) {
      const exactKey = mapEntries.find(([ch]) => normUpper(ch) === normUpper(resolvedChamber));
      if (exactKey) {
        resolvedChamber = exactKey[0];
      } else if (mapEntries.length > 0) {
        resolvedChamber =
          (matchedScen?.should_quarantine_etch_chamber &&
          Object.prototype.hasOwnProperty.call(fdcMap, matchedScen.should_quarantine_etch_chamber)
            ? matchedScen.should_quarantine_etch_chamber
            : mapEntries[0][0]) || resolvedChamber;
      }
    } else if (!resolvedChamber && mapEntries.length > 0) {
      resolvedChamber =
        (matchedScen?.should_quarantine_etch_chamber &&
        Object.prototype.hasOwnProperty.call(fdcMap, matchedScen.should_quarantine_etch_chamber)
          ? matchedScen.should_quarantine_etch_chamber
          : mapEntries[0][0]) || "";
    }

    const mappedFdcWafer =
      (resolvedChamber && fdcMap[resolvedChamber]) ||
      (mapEntries.length > 0 ? mapEntries[0][1] : "") ||
      "";

    return {
      targetTab: "fdc",
      lotId: ctxLot || matchedScen?.lot_id || "",
      waferId: ctxWafer || matchedScen?.wafer_id || "",
      fdcWaferId: mappedFdcWafer || ctxFdcWafer || "",
      chamber: resolvedChamber || "",
      matchedScenarioId: matchedScen?.scenario_id || "",
    };
  }

  if (targetTab === "yms") {
    let matchedScen = null;
    let matchedChamber = "";

    if (ctxFdcWafer) {
      const fdcLow = normLower(ctxFdcWafer);
      for (const s of ordered) {
        const entries = Object.entries(s?.fdc_wafer_map || {});
        const hit = entries.find(([, w]) => normLower(w) === fdcLow);
        if (hit) {
          matchedScen = s;
          matchedChamber = hit[0];
          break;
        }
      }
    }
    if (!matchedScen && ctxLot) {
      matchedScen = ordered.find((s) => normUpper(s?.lot_id) === normUpper(ctxLot)) || null;
    }
    if (!matchedScen && activeContext?.matchesIncident !== false && selectedScenarioObj) {
      matchedScen = selectedScenarioObj;
    }

    const resolvedLotId = matchedScen?.lot_id || ctxLot || "";
    const resolvedWaferId =
      matchedScen && normUpper(matchedScen.lot_id) === normUpper(resolvedLotId)
        ? matchedScen.wafer_id || (normUpper(ctxLot) === normUpper(resolvedLotId) ? ctxWafer : "")
        : ctxWafer;

    return {
      targetTab: "yms",
      lotId: resolvedLotId,
      waferId: resolvedWaferId || "",
      fdcWaferId: ctxFdcWafer,
      chamber: matchedChamber || ctxChamber || "",
      matchedScenarioId: matchedScen?.scenario_id || "",
    };
  }

  return {
    targetTab,
    lotId: ctxLot,
    waferId: ctxWafer,
    fdcWaferId: ctxFdcWafer,
    chamber: ctxChamber,
    matchedScenarioId: "",
  };
}
