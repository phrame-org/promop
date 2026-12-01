import { render, screen } from '@testing-library/react';
import { describe, it, expect, vi } from 'vitest';
import Field from './Field';
import { ProvisionalContext } from './ProvisionalContext';

const ctx = (fields: string[]) => ({ marks: {}, patientMode: false, patientFields: new Set(fields) });

describe('Field: the patient-contributed mark (#3009)', () => {
  it('puts a P to the right of the value', () => {
    render(
      <ProvisionalContext.Provider value={ctx(['city'])}>
        <Field label="City" name="city" type="text" value="Springfield" onChange={vi.fn()} />
      </ProvisionalContext.Provider>,
    );
    const input = screen.getByDisplayValue('Springfield');
    const badge = screen.getByTestId('patient-contributed-city');
    // The badge follows the control in document order.
    expect(input.compareDocumentPosition(badge) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it('marks a created field by its custom_fields name', () => {
    render(
      <ProvisionalContext.Provider value={ctx(['custom_fields.mood'])}>
        <Field label="Mood" name="mood" markName="custom_fields.mood" type="text" value="good" onChange={vi.fn()} />
      </ProvisionalContext.Provider>,
    );
    expect(screen.getByTestId('patient-contributed-custom_fields.mood')).toBeInTheDocument();
  });

  it('leaves other fields unmarked', () => {
    render(
      <ProvisionalContext.Provider value={ctx(['city'])}>
        <Field label="Region" name="region" type="text" value="X" onChange={vi.fn()} />
      </ProvisionalContext.Provider>,
    );
    expect(screen.queryByTestId('patient-contributed-region')).toBeNull();
  });
});
