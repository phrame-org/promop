import {
  Children, isValidElement, useContext, useEffect, useRef, useState,
  type DragEvent, type KeyboardEvent, type ReactElement, type ReactNode,
} from 'react';
import { GripVertical } from 'lucide-react';
import { KeyMetricsContext, METRIC_LABEL_MIME, METRIC_MIME } from './keyMetrics';

const STORAGE_KEY = 'promop-wearable-chart-order';

type Saved = Record<string, string[]>;

function readSaved(): Saved {
  try {
    const saved = JSON.parse(localStorage.getItem(STORAGE_KEY) || '{}');
    return saved && typeof saved === 'object' && !Array.isArray(saved) ? saved : {};
  } catch {
    return {};
  }
}

function writeSaved(section: string, order: string[]) {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify({ ...readSaved(), [section]: order }));
  } catch {
    // Storage that is full or switched off costs the arrangement, not the page.
  }
}

interface Item { name: string; label: string; className?: string; node: ReactNode }

/** A child is a field, or a `div` that gives one field its grid placement. */
function toItem(child: ReactElement): Item | null {
  const props = child.props as { name?: string; label?: string; className?: string; children?: ReactNode };
  if (typeof props.name === 'string') {
    return { name: props.name, label: props.label ?? props.name, node: child };
  }
  const inner = Children.toArray(props.children).find(isValidElement);
  const found = inner ? toItem(inner as ReactElement) : null;
  return found && { ...found, className: props.className };
}

/** The saved order first, for the fields still here; the rest as the section lists them. */
function arrange(items: Item[], saved: unknown): Item[] {
  const names = Array.isArray(saved) ? saved.filter((n): n is string => typeof n === 'string') : [];
  const byName = new Map(items.map((item) => [item.name, item]));
  const first = [...new Set(names)].flatMap((name) => byName.get(name) ?? []);
  return [...first, ...items.filter((item) => !first.includes(item))];
}

/**
 * A section's metric fields, two to a line, which the reader can rearrange:
 * drag a field's handle onto another field, or focus the handle and press an arrow key. The
 * arrangement is kept in this browser, per section. Where the tab has a Key
 * Health Metrics strip, the same handle is dragged onto it (or Enter pressed).
 */
export default function SortableMetricGrid({ section, children, readOnly = false }: { section: string; children: ReactNode; readOnly?: boolean }) {
  const items = Children.toArray(children).filter(isValidElement)
    .flatMap((child) => toItem(child as ReactElement) ?? []);
  const [saved, setSaved] = useState<string[] | undefined>(() => readSaved()[section]);
  const [dragging, setDragging] = useState<string | null>(null);
  const [over, setOver] = useState<string | null>(null);
  const [moved, setMoved] = useState('');
  const keyMetrics = useContext(KeyMetricsContext);
  const handles = useRef(new Map<string, HTMLButtonElement>());
  // A cell moved later in the list is re-inserted, which blurs the handle in it.
  const refocus = useRef<string | null>(null);
  useEffect(() => {
    if (refocus.current) handles.current.get(refocus.current)?.focus();
    refocus.current = null;
  });
  const ordered = arrange(items, saved);

  const move = (name: string, to: number) => {
    const names = ordered.map((item) => item.name);
    const from = names.indexOf(name);
    if (from < 0 || to < 0 || to >= names.length || from === to) return;
    names.splice(to, 0, ...names.splice(from, 1));
    setSaved(names);
    writeSaved(section, names);
    const label = ordered[from].label;
    setMoved(`${label} moved to position ${to + 1} of ${names.length}`);
  };

  const onKeyDown = (event: KeyboardEvent, name: string, index: number) => {
    if (event.key === 'Enter' && keyMetrics) {
      // Enter is the keyboard's way to the strip a drag reaches.
      event.preventDefault();
      keyMetrics.toggle(name, ordered[index].label);
      return;
    }
    const step = { ArrowLeft: -1, ArrowUp: -1, ArrowRight: 1, ArrowDown: 1 }[event.key];
    if (step === undefined) return;
    event.preventDefault();
    refocus.current = name;
    move(name, index + step);
  };

  const onDrop = (event: DragEvent, index: number) => {
    event.preventDefault();
    if (dragging) move(dragging, index);
    setDragging(null);
    setOver(null);
  };

  return (
    <div className="grid grid-cols-1 gap-x-8 gap-y-5 sm:grid-cols-2">
      {ordered.map((item, index) => (
        <div
          key={item.name}
          data-field={item.name}
          onDragOver={(event) => {
            if (!dragging) return;
            event.preventDefault();
            if (over !== item.name) setOver(item.name);
          }}
          onDrop={(event) => onDrop(event, index)}
          className={[
            'group/metric relative rounded-md',
            item.className ?? '',
            dragging === item.name ? 'opacity-50' : '',
            over === item.name && dragging !== item.name ? 'outline outline-2 outline-offset-4 outline-teal-600' : '',
          ].join(' ').trim()}
        >
          {!readOnly && (
          <button
            type="button"
            aria-label={`Move ${item.label}`}
            ref={(node) => {
              if (node) handles.current.set(item.name, node);
              else handles.current.delete(item.name);
            }}
            // Only the handle drags, so the values and legends stay selectable.
            draggable
            onDragStart={(event) => {
              event.dataTransfer.effectAllowed = 'copyMove';
              event.dataTransfer.setData('text/plain', item.name);
              event.dataTransfer.setData(METRIC_MIME, item.name);
              event.dataTransfer.setData(METRIC_LABEL_MIME, item.label);
              const cell = event.currentTarget.parentElement;
              if (cell) event.dataTransfer.setDragImage?.(cell, cell.offsetWidth - 12, 12);
              setDragging(item.name);
            }}
            onDragEnd={() => { setDragging(null); setOver(null); }}
            title={keyMetrics
              ? 'Drag to rearrange or onto Key Health Metrics; arrow keys move it, Enter adds or removes it there'
              : 'Drag to rearrange, or press an arrow key'}
            onKeyDown={(event) => onKeyDown(event, item.name, index)}
            className="absolute right-0 top-0 cursor-grab rounded p-0.5 text-muted-foreground opacity-40 hover:bg-muted hover:opacity-100 focus-visible:opacity-100 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 group-hover/metric:opacity-100"
          >
            <GripVertical aria-hidden="true" size={14} />
          </button>
          )}
          {item.node}
        </div>
      ))}
      <span role="status" className="sr-only">{moved}</span>
    </div>
  );
}
