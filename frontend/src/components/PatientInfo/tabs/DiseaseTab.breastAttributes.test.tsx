import { render, screen, fireEvent } from '@testing-library/react';
import { describe, it, expect, vi } from 'vitest';
import DiseaseTab from './DiseaseTab';

const DESCRIPTORS = {
  breast_tumor_laterality: {
    kind: 'direct', writable: true, target: 'patient_record', value_kind: 'string',
    options: ['Left', 'Right', 'Bilateral', 'Unknown'].map((value) => ({ value })),
  },
  breast_tumor_location: {
    kind: 'direct', writable: true, target: 'patient_record', value_kind: 'string',
    multiple: true,
    options: [
      'Upper Outer Quadrant (UOQ)', 'Upper Inner Quadrant (UIQ)',
      'Lower Outer Quadrant (LOQ)', 'Lower Inner Quadrant (LIQ)',
      'Central Portion of Breast', 'Nipple and Areola',
      'Axillary Tail of Breast', 'Overlapping Sites of Breast',
      'Other Specified Site', 'Unknown',
    ].map((value) => ({ value })),
  },
  distant_metastasis_sites: {
    kind: 'direct', writable: true, target: 'patient_record', value_kind: 'string',
    multiple: true,
    options: [
      'Bone', 'Lung', 'Liver', 'Central Nervous System', 'Distant Lymph Nodes',
      'Peritoneum', 'Pleura', 'Skin', 'Other', 'None',
    ].map((value) => ({ value })),
  },
};

vi.mock('@/hooks/useWritableFields', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/hooks/useWritableFields')>();
  return {
    ...actual,
    useWritableFields: () => ({ descriptors: DESCRIPTORS, loading: false, error: false }),
  };
});

vi.mock('@/hooks/useVocabulary', () => ({
  useVocabulary: () => ({ options: [], loading: false, error: false, source: undefined }),
}));

vi.mock('@/components/UI/VocabularyTooltip', () => ({
  VocabularyTooltip: () => null,
}));

vi.mock('../controls/SelectControl', () => ({
  default: ({
    value, options, ariaLabel, onChange,
  }: {
    value: unknown;
    options: { value: unknown; label: string }[];
    ariaLabel?: string;
    onChange: (v: unknown) => void;
  }) => (
    <select
      aria-label={ariaLabel}
      value={value == null ? '' : String(value)}
      onChange={(e) => onChange(e.target.value)}
    >
      <option value="">Select…</option>
      {options.map((o) => (
        <option key={String(o.value)} value={String(o.value)}>{o.label}</option>
      ))}
    </select>
  ),
}));

vi.mock('../controls/MultiSelectControl', () => ({
  default: ({
    options, selectedValues, display, onChange, ariaLabel,
  }: {
    options: { value: string; label: string }[];
    selectedValues: string[];
    display: string;
    ariaLabel?: string;
    onChange: (v: unknown[]) => void;
  }) => (
    <div>
      <span data-testid="ms-display" aria-label={ariaLabel}>{display}</span>
      {options.map((o) => (
        <button
          key={o.value}
          type="button"
          data-testid={`ms-opt-${o.value}`}
          aria-pressed={selectedValues.includes(o.value)}
          onClick={() => onChange(
            selectedValues.includes(o.value)
              ? selectedValues.filter((v) => v !== o.value)
              : [...selectedValues, o.value],
          )}
        >
          {o.label}
        </button>
      ))}
    </div>
  ),
}));

function renderBreast(
  formData: Record<string, unknown> = {},
  onChange = vi.fn(),
) {
  return render(
    <DiseaseTab
      diseaseType="breast"
      formData={{ disease: 'Breast Cancer', ...formData }}
      onChange={onChange}
    />,
  );
}

describe('DiseaseTab — breast tumor laterality and location (#2969)', () => {
  it('shows the stored laterality and every selected site', () => {
    renderBreast({
      breast_tumor_laterality: 'Left',
      breast_tumor_location: 'Upper Outer Quadrant (UOQ), Nipple and Areola',
    });

    expect(screen.getByLabelText('Breast Tumor Laterality')).toHaveValue('Left');
    expect(screen.getByLabelText('Breast Tumor Location')).toHaveTextContent(
      'Upper Outer Quadrant (UOQ), Nipple and Areola');
    expect(screen.getByTestId('ms-opt-Upper Outer Quadrant (UOQ)'))
      .toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByTestId('ms-opt-Nipple and Areola'))
      .toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByTestId('ms-opt-Lower Inner Quadrant (LIQ)'))
      .toHaveAttribute('aria-pressed', 'false');
  });

  it('writes a chosen site into the comma-joined answer', () => {
    const onChange = vi.fn();
    renderBreast({
      breast_tumor_location: 'Upper Outer Quadrant (UOQ)',
    }, onChange);

    fireEvent.click(screen.getByTestId('ms-opt-Nipple and Areola'));

    expect(onChange).toHaveBeenCalledWith(
      'breast_tumor_location', 'Upper Outer Quadrant (UOQ),Nipple and Areola');
  });

  it('writes the laterality as the single selected answer', () => {
    const onChange = vi.fn();
    renderBreast({ breast_tumor_laterality: 'Left' }, onChange);

    fireEvent.change(screen.getByLabelText('Breast Tumor Laterality'), {
      target: { value: 'Bilateral' },
    });

    expect(onChange).toHaveBeenCalledWith('breast_tumor_laterality', 'Bilateral');
  });
});

describe('DiseaseTab — sites of distant metastasis (#3069)', () => {
  it('shows the stored set and writes the chosen sites', () => {
    const onChange = vi.fn();
    renderBreast({ distant_metastasis_sites: 'Bone' }, onChange);

    expect(screen.getByLabelText('Sites of Distant Metastasis')).toHaveTextContent('Bone');
    expect(screen.getByTestId('ms-opt-Bone')).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByTestId('ms-opt-None')).toHaveAttribute('aria-pressed', 'false');

    fireEvent.click(screen.getByTestId('ms-opt-Lung'));

    expect(onChange).toHaveBeenCalledWith('distant_metastasis_sites', 'Bone,Lung');
  });
});
