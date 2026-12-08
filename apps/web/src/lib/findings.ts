import type { TFunction } from "i18next";

type Params = Record<string, unknown>;
type FindingLike = { rule_id: string; message: string; params?: Params | null };

/** Rule messages that need no values: translated from the rule id alone. */
const NO_PARAMS = new Set([
  "footprint.present",
  "mpn.present",
  "manufacturer.present",
  "value.zero_ohm",
  "capacitor.voltage_rating",
  "iec60601.mains_fuse",
  "iec60601.y_capacitor",
  "iec60601.battery",
]);

const keyOf = (ruleId: string) => `findings.rules.${ruleId.replaceAll(".", "_")}`;

/**
 * A rule finding in the UI language. Deterministic rules send their values as ``params`` and
 * are rendered from a template; anything else (agent findings, already written in the run's
 * language; runs saved before ``params`` existed) keeps the stored text.
 */
export function findingMessage(f: FindingLike, t: TFunction): string {
  const params = f.params ?? {};
  const hasParams = Object.keys(params).length > 0;
  const key = keyOf(f.rule_id);
  if (!t(key, { defaultValue: "" }) || (!hasParams && !NO_PARAMS.has(f.rule_id))) return f.message;
  const kind = typeof params.kind === "string" ? params.kind : "";
  const source = typeof params.source === "string" ? params.source : "";
  return t(key, {
    ...params,
    kind: kind ? t(`findings.kinds.${kind}`, { defaultValue: kind }) : "",
    source: source ? t(`findings.sources.${source}`, { defaultValue: source }) : "",
    mopp: t(params.mopp2 ? "findings.mopp2" : "findings.moppGeneric"),
    defibClause: params.defib ? t("findings.defibClause") : "",
  });
}

/** A BOM field name (``quantity``, ``mpn``...) as the UI calls it. */
export function fieldLabel(field: string, t: TFunction): string {
  return t(`findings.fields.${field}`, { defaultValue: field });
}

/**
 * Why a field has its value. A deterministic rule writes a fixed English rationale, shown in the
 * UI language by its rule id; an agent's rationale is already in the run's language.
 */
export function rationaleText(
  p: { kind: string; rule_id?: string | null; rationale?: string | null },
  t: TFunction,
): string {
  const text = p.rationale ?? "";
  if (p.kind !== "rule" || !p.rule_id || !text) return text;
  return t(`findings.rationale.${p.rule_id.replaceAll(".", "_")}`, { defaultValue: text });
}
