export const SUB_TAB_KEYS = ['activity', 'workouts', 'sleep', 'body', 'heart', 'gait'] as const;
export type SubTabKey = typeof SUB_TAB_KEYS[number];

export const SUB_TAB_LABELS: Record<SubTabKey, string> = {
  activity: 'Activity', workouts: 'Workouts', sleep: 'Sleep', body: 'Body', heart: 'Heart', gait: 'Gait',
};

export const subTabId = (key: SubTabKey) => `wearable-subtab-${key}`;
export const subTabPanelId = (key: SubTabKey) => `wearable-subtab-panel-${key}`;
