/** The learning timeline's closed item kinds and actions (Phase 18 D7). */
export const JOURNEY_KINDS = ["skill", "memory", "fact", "intent"] as const;
export type JourneyKind = (typeof JOURNEY_KINDS)[number];

export const JOURNEY_ACTIONS = ["forget", "restore"] as const;
export type JourneyAction = (typeof JOURNEY_ACTIONS)[number];

export function isJourneyKind(value: string): value is JourneyKind {
  return (JOURNEY_KINDS as readonly string[]).includes(value);
}

export function isJourneyAction(value: string): value is JourneyAction {
  return (JOURNEY_ACTIONS as readonly string[]).includes(value);
}
