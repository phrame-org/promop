import { useRef } from 'react';
import type { KeyboardEvent } from 'react';
import { SUB_TAB_LABELS, subTabId, subTabPanelId, type SubTabKey } from './subTabKeys';

/**
 * The Wearables page's sections as a row of tabs, the same names the phone apps use.
 * The tabs-pattern: one tab stop (the chosen tab), arrow keys, Home and End move between
 * tabs, and each tab names the panel that WearableTab renders beneath.
 */
export default function WearableSubTabs({ tabs, selected, onSelect }: {
  tabs: readonly SubTabKey[]; selected: SubTabKey; onSelect: (key: SubTabKey) => void;
}) {
  const buttons = useRef<Partial<Record<SubTabKey, HTMLButtonElement | null>>>({});

  const move = (event: KeyboardEvent, index: number) => {
    const last = tabs.length - 1;
    const target = event.key === 'ArrowRight' ? (index === last ? 0 : index + 1)
      : event.key === 'ArrowLeft' ? (index === 0 ? last : index - 1)
        : event.key === 'Home' ? 0
          : event.key === 'End' ? last : -1;
    if (target < 0) return;
    event.preventDefault();
    onSelect(tabs[target]);
    buttons.current[tabs[target]]?.focus();
  };

  return (
    <div role="tablist" aria-label="Wearable sections" className="mb-6 flex gap-1 overflow-x-auto border-b border-portal-border">
      {tabs.map((key, index) => {
        const on = key === selected;
        return (
          <button
            key={key}
            ref={(el) => { buttons.current[key] = el; }}
            type="button"
            role="tab"
            id={subTabId(key)}
            aria-selected={on}
            aria-controls={subTabPanelId(key)}
            tabIndex={on ? 0 : -1}
            data-testid={`wearable-subtab-${key}`}
            onClick={() => onSelect(key)}
            onKeyDown={(event) => move(event, index)}
            className={`-mb-px whitespace-nowrap border-b-2 px-4 py-2 text-sm font-medium ${
              on ? 'border-portal-brand text-portal-brand' : 'border-transparent text-gray-500 hover:text-gray-700'}`}
          >
            {SUB_TAB_LABELS[key]}
          </button>
        );
      })}
    </div>
  );
}
