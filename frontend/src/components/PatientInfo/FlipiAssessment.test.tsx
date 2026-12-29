import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import FlipiAssessment from './FlipiAssessment';

describe('FLIPI-1 computed score', () => {
  it('shows the calculated score and its risk band', () => {
    render(<FlipiAssessment score={2} risk="Intermediate" />);
    expect(screen.getByText('FLIPI Score: 2 / 5 — Intermediate risk')).toBeInTheDocument();
  });

  it('shows a real score of zero instead of calling it unassessed', () => {
    render(<FlipiAssessment score={0} risk="Low" />);
    expect(screen.getByText('FLIPI Score: 0 / 5 — Low risk')).toBeInTheDocument();
  });

  it('says what is missing when no score can be calculated', () => {
    render(<FlipiAssessment score={null} />);
    expect(screen.getByText('FLIPI Score: Not assessed — all five inputs are needed')).toBeInTheDocument();
  });

  it('treats an empty string as unassessed, not a score of zero', () => {
    render(<FlipiAssessment score="" />);
    expect(screen.getByText('FLIPI Score: Not assessed — all five inputs are needed')).toBeInTheDocument();
  });

  it('derives the band when the server did not send a category', () => {
    render(<FlipiAssessment score={3} />);
    expect(screen.getByText('FLIPI Score: 3 / 5 — High risk')).toBeInTheDocument();
  });

  it('does not offer the removed risk-factor checklist', () => {
    render(<FlipiAssessment score={3} risk="High" />);
    expect(screen.queryAllByRole('checkbox')).toHaveLength(0);
    expect(screen.queryByText(/Record no risk factors/)).not.toBeInTheDocument();
  });

  it('shares the tab chrome instead of bringing its own card (#2619)', () => {
    render(<FlipiAssessment score={1} risk="Low" />);
    const group = screen.getByRole('group', { name: 'FLIPI-1 assessment' });
    expect(group).not.toHaveClass('border');
    expect(group).not.toHaveClass('rounded-md');
  });
});
