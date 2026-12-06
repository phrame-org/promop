import { fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it } from 'vitest';
import SortableMetricGrid from './SortableMetricGrid';

function Field({ name, label }: { name: string; label: string }) {
  return <div data-testid="field" data-name={name}>{label}</div>;
}

function renderGrid(section = 'activity') {
  return render(
    <SortableMetricGrid section={section}>
      <Field name="steps" label="Steps" />
      <div className="sm:col-span-2"><Field name="trend" label="Trend" /></div>
      <Field name="distance" label="Distance" />
    </SortableMetricGrid>,
  );
}

const order = () => screen.getAllByTestId('field').map((el) => el.dataset.name);
const cell = (name: string) => document.querySelector(`[data-field="${name}"]`) as HTMLElement;
const transfer = { setData: () => {}, effectAllowed: '' };

describe('a section whose charts can be rearranged', () => {
  beforeEach(() => localStorage.clear());

  it('lists the fields as the section gives them, a wrapped one keeping its placement', () => {
    renderGrid();
    expect(order()).toEqual(['steps', 'trend', 'distance']);
    expect(cell('trend')).toHaveClass('sm:col-span-2');
  });

  it('moves a field to where it is dropped, and keeps the order in this browser', () => {
    const first = renderGrid();
    fireEvent.dragStart(screen.getByRole('button', { name: 'Move Distance' }), { dataTransfer: transfer });
    fireEvent.dragOver(cell('steps'), { dataTransfer: transfer });
    fireEvent.drop(cell('steps'), { dataTransfer: transfer });
    expect(order()).toEqual(['distance', 'steps', 'trend']);
    first.unmount();
    renderGrid();
    expect(order()).toEqual(['distance', 'steps', 'trend']);
  });

  it('moves a field with the arrow keys on its handle, and says where it went', () => {
    renderGrid();
    fireEvent.keyDown(screen.getByRole('button', { name: 'Move Steps' }), { key: 'ArrowRight' });
    expect(order()).toEqual(['trend', 'steps', 'distance']);
    expect(screen.getByRole('status')).toHaveTextContent('Steps moved to position 2 of 3');
    // The first field has nowhere earlier to go.
    fireEvent.keyDown(screen.getByRole('button', { name: 'Move Trend' }), { key: 'ArrowLeft' });
    expect(order()).toEqual(['trend', 'steps', 'distance']);
  });

  it('keeps the handle focused through keyboard moves in either direction', () => {
    renderGrid();
    const handle = screen.getByRole('button', { name: 'Move Steps' });
    handle.focus();
    fireEvent.keyDown(handle, { key: 'ArrowRight' });
    fireEvent.keyDown(screen.getByRole('button', { name: 'Move Steps' }), { key: 'ArrowRight' });
    expect(order()).toEqual(['trend', 'distance', 'steps']);
    expect(screen.getByRole('button', { name: 'Move Steps' })).toHaveFocus();
  });

  it('drags by the handle only, so a field\'s text can still be selected', () => {
    renderGrid();
    expect(cell('steps')).not.toHaveAttribute('draggable');
    expect(screen.getByRole('button', { name: 'Move Steps' })).toHaveAttribute('draggable', 'true');
  });

  it('keeps one section\'s order apart from another\'s', () => {
    const activity = renderGrid('activity');
    fireEvent.keyDown(screen.getByRole('button', { name: 'Move Steps' }), { key: 'ArrowRight' });
    activity.unmount();
    renderGrid('energy');
    expect(order()).toEqual(['steps', 'trend', 'distance']);
  });

  it('places a field the saved order does not know after the ones it does', () => {
    localStorage.setItem('promop-wearable-chart-order', JSON.stringify({ activity: ['distance', 'gone', 'steps'] }));
    renderGrid();
    expect(order()).toEqual(['distance', 'steps', 'trend']);
  });

  it('ignores a saved order that is not a list', () => {
    localStorage.setItem('promop-wearable-chart-order', '{"activity": "steps"}');
    renderGrid();
    expect(order()).toEqual(['steps', 'trend', 'distance']);
  });
});
