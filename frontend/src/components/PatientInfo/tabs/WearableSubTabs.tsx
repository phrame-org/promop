import { SUB_TAB_LABELS, type SubTabKey } from './subTabKeys';

/** The Wearables page's sections as a row of tabs, the same names the phone apps use. */
export default function WearableSubTabs({ tabs, selected, onSelect }: {
  tabs: readonly SubTabKey[]; selected: SubTabKey; onSelect: (key: SubTabKey) => void;
}) {
  return (
    <div role="tablist" aria-label="Wearable sections" className="mb-6 flex gap-1 overflow-x-auto border-b border-portal-border">
      {tabs.map((key) => {
        const on = key === selected;
        return (
          <button
            key={key}
            type="button"
            role="tab"
            aria-selected={on}
            data-testid={`wearable-subtab-${key}`}
            onClick={() => onSelect(key)}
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
