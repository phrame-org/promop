// A device keeps its colour on every chart, whichever others are beside it:
// Garmin green, Oura purple, WHOOP red, the Apple Watch blue (#3390; Apple Health, the
// phone's store, keeps its orange). A source not listed here takes a spare colour.
const DEVICE_COLORS: Record<string, string> = {
  Garmin: '#0f766e', Oura: '#7c3aed', Whoop: '#b91c1c', AppleWatch: '#1d4ed8', Apple: '#c2410c',
  HealthConnect: '#0369a1', other: '#64748b',
};
const SPARE_COLORS = ['#be185d', '#a16207', '#4d7c0f'];

export function sourceColor(source: string, index: number) {
  return DEVICE_COLORS[source] ?? SPARE_COLORS[index % SPARE_COLORS.length];
}

