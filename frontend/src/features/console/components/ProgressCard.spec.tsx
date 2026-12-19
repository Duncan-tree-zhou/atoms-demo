import { render, screen, within } from '@testing-library/react';
import '@/UI/Layout/global.css';
import { makeProgress } from '@/test/fixtures';
import { formatElapsed, ProgressCard } from './ProgressCard';

describe('ProgressCard component layout', () => {
  test('Should wrap long titles, details and labels without horizontal overflow on a narrow card', () => {
    const longTitle = 'W'.repeat(80);
    const longDetail = 'D'.repeat(240);
    const longLabel = 'L'.repeat(60);
    render(
      <div style={{ width: '320px' }}>
        <ProgressCard
          placeholder={null}
          progress={makeProgress({
            title: longTitle,
            detail: longDetail,
            plan: [{ id: 'step', label: longLabel, status: 'in_progress' }],
          })}
          startedAt={Date.now()}
        />
      </div>,
    );
    const card = screen.getByRole('region', {
      name: `Progress: ${longTitle}`,
    });
    expect(card).toMatchTextContent(new RegExp(longLabel));
    expect(card.scrollWidth).toBeLessThanOrEqual(card.clientWidth + 1);
    const heading = within(card).getByRole('heading', { level: 2 });
    expect(getComputedStyle(heading).overflowWrap).toBe('break-word');
    const label = within(card).getByText(longLabel);
    expect(getComputedStyle(label).overflowWrap).toBe('break-word');
  });

  test('Should format elapsed values and render placeholder/safe text without elements', () => {
    expect(formatElapsed(0)).toBe('0:00');
    expect(formatElapsed(999)).toBe('0:00');
    expect(formatElapsed(1000)).toBe('0:01');
    expect(formatElapsed(61_000)).toBe('1:01');
    expect(formatElapsed(-5)).toBe('0:00');

    render(
      <ProgressCard
        placeholder="queued"
        progress={null}
        startedAt={Date.now()}
      />,
    );
    const card = screen.getByRole('region', {
      name: 'Progress: Waiting for a generation slot…',
    });
    expect(within(card).getByText('Queued')).toBeInTheDocument();
    expect(within(card).getByRole('timer')).toBeInTheDocument();
  });
});
