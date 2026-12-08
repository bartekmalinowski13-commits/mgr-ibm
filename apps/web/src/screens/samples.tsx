/** Catalogue keys of the sample projects (``bomagent_api.samples.catalog``), in its order. */
export const SAMPLE_KEYS = [
  "ecg-frontend",
  "eeg-2ch",
  "pulse-oximeter",
  "ecg-patch",
  "thermometer",
] as const;
export type SampleKey = (typeof SAMPLE_KEYS)[number];

export interface SampleDevice {
  appliedPart: "B" | "BF" | "CF";
  power: "battery" | "usb" | "mains";
  defib: boolean;
}

/**
 * The device each sample project's files describe: its IEC 60601 requirements, filled in when a
 * run starts on the sample (see docs/DECISIONS_LOG.md for the ECG patch and the thermometer).
 */
export const SAMPLE_DEVICES: Record<SampleKey, SampleDevice> = {
  "ecg-frontend": { appliedPart: "BF", power: "battery", defib: true },
  "eeg-2ch": { appliedPart: "CF", power: "battery", defib: false },
  "pulse-oximeter": { appliedPart: "BF", power: "usb", defib: false },
  "ecg-patch": { appliedPart: "BF", power: "battery", defib: true },
  thermometer: { appliedPart: "BF", power: "battery", defib: false },
};

export const isSampleKey = (key: string | null | undefined): key is SampleKey =>
  !!key && (SAMPLE_KEYS as readonly string[]).includes(key);

/**
 * Line drawings of the sample devices (ADR-0019): 1.4 px ink stroke, no fill, rounded
 * joins, exactly one solid element per drawing.
 */
export function SampleArt({ sample }: { sample: SampleKey }) {
  const line = {
    fill: "none",
    stroke: "currentColor",
    strokeWidth: 1.4,
    strokeLinecap: "round",
    strokeLinejoin: "round",
  } as const;
  return (
    <svg viewBox="0 0 120 80" aria-hidden className="h-20 w-[120px] text-ink">
      <g {...line}>
        {sample === "ecg-frontend" ? (
          <>
            <rect x="38" y="6" width="44" height="38" rx="7" />
            <rect x="44" y="12" width="26" height="16" rx="2" />
            <path d="M46 21 h5 l2-4 3 8 2-4 h12" />
            <path d="M50 44 C50 58 36 54 26 66" />
            <path d="M60 44 V67" />
            <path d="M70 44 C70 58 84 54 94 66" />
            <circle cx="24" cy="69" r="3" />
            <circle cx="60" cy="70" r="3" />
            <circle cx="96" cy="69" r="3" />
            <path d="M46 36 h14" />
          </>
        ) : null}
        {sample === "pulse-oximeter" ? (
          <>
            <rect x="14" y="20" width="80" height="18" rx="9" />
            <rect x="14" y="43" width="80" height="16" rx="8" />
            <rect x="50" y="25" width="24" height="7" rx="2" />
            <path d="M6 40.5 H100" strokeDasharray="3 3" />
            <path d="M94 29 L108 22 M94 51 L108 58" />
          </>
        ) : null}
        {sample === "eeg-2ch" ? (
          <>
            <rect x="8" y="28" width="104" height="42" rx="3" />
            {[0, 1, 2, 3].map((i) => (
              <circle key={i} cx={26 + i * 20} cy="40" r="3.6" />
            ))}
            <rect x="16" y="54" width="32" height="8" rx="1.5" />
            <path d="M32 28 V10 M27 10 H37" />
            <circle cx="96" cy="58" r="6" />
          </>
        ) : null}
        {sample === "ecg-patch" ? (
          <>
            <rect x="10" y="22" width="100" height="40" rx="20" />
            <circle cx="30" cy="42" r="8" />
            <circle cx="90" cy="42" r="8" />
            <rect x="46" y="32" width="28" height="20" rx="3" />
            <path d="M50 42 h5 l2-4 3 8 2-4 h8" />
          </>
        ) : null}
        {sample === "thermometer" ? (
          <>
            <path d="M8 40 L30 36 V44 Z" />
            <rect x="30" y="30" width="80" height="20" rx="10" />
            <rect x="44" y="35" width="30" height="10" rx="2" />
            <path d="M49 40 h8 M60 40 h8" />
            <circle cx="96" cy="40" r="4" />
          </>
        ) : null}
      </g>
      {sample === "ecg-frontend" ? <circle cx="75" cy="19" r="3" fill="currentColor" /> : null}
      {sample === "pulse-oximeter" ? <circle cx="32" cy="51" r="3.4" fill="currentColor" /> : null}
      {sample === "eeg-2ch" ? <circle cx="96" cy="58" r="3.2" fill="currentColor" /> : null}
      {sample === "ecg-patch" ? <circle cx="30" cy="42" r="3.4" fill="currentColor" /> : null}
      {sample === "thermometer" ? <circle cx="96" cy="40" r="2.2" fill="currentColor" /> : null}
    </svg>
  );
}
