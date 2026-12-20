import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from '@testing-library/react';
import { page } from 'vitest/browser';
import '@/UI/Layout/global.css';
import { TokenCountValue } from './TokenCountValue';

beforeEach(async () => {
  await page.viewport(1280, 900);
});

afterAll(async () => {
  await page.viewport(1280, 800);
});

describe('TokenCountValue tooltip presentation', () => {
  test('Should render one custom tooltip with no native title and an exact accessible value', async () => {
    render(<TokenCountValue value={2_000_075} />);

    const trigger = screen.getByRole('button', {
      name: '2M (2,000,075 tokens)',
    });
    expect(trigger).toHaveAttribute('data-token-count', '2M');
    expect(trigger).toHaveAttribute('data-token-exact', '2,000,075 tokens');
    expect(trigger).not.toHaveAttribute('title');
    expect(trigger).toHaveAttribute('tabindex', '0');
    expect(trigger.className).toContain('focus-visible:ring');
    expect(trigger).not.toHaveAttribute('aria-describedby');
    expect(screen.getByText('Exact value: 2,000,075 tokens')).toHaveClass(
      'sr-only',
    );
    expect(screen.queryByRole('tooltip')).not.toBeInTheDocument();

    fireEvent.mouseEnter(trigger);
    const tooltip = await screen.findByRole('tooltip');
    expect(tooltip).toHaveTextContent('2,000,075 tokens');
    expect(tooltip.parentElement).toBe(document.body);
    expect(tooltip.className).toContain('fixed');
    expect(trigger).toHaveAttribute('aria-describedby', tooltip.id);
    expect(trigger).not.toHaveAttribute('title');
    expect(document.querySelectorAll('[role="tooltip"]')).toHaveLength(1);

    fireEvent.mouseLeave(trigger);
    expect(screen.queryByRole('tooltip')).not.toBeInTheDocument();
    expect(trigger).not.toHaveAttribute('aria-describedby');
  });

  test('Should render non-abbreviated and missing values as plain text without title or tooltip', () => {
    const view = render(<TokenCountValue value={999} />);
    const plain = screen.getByText('999');
    expect(plain.tagName).toBe('SPAN');
    expect(plain).toHaveAttribute('data-token-count', '999');
    expect(plain).not.toHaveAttribute('title');
    expect(plain).not.toHaveAttribute('tabindex');
    expect(screen.queryByRole('button')).not.toBeInTheDocument();
    expect(screen.queryByRole('tooltip')).not.toBeInTheDocument();

    view.rerender(<TokenCountValue value={Number.NaN} />);
    const missing = screen.getByText('—');
    expect(missing.tagName).toBe('SPAN');
    expect(missing).not.toHaveAttribute('title');
    expect(screen.queryByRole('button')).not.toBeInTheDocument();
    expect(screen.queryByRole('tooltip')).not.toBeInTheDocument();
  });

  test('Should separate hover and focus state without hiding or duplicating the tooltip', async () => {
    render(<TokenCountValue value={1_250_000} />);
    const trigger = screen.getByRole('button', {
      name: '1.3M (1,250,000 tokens)',
    });

    // A focus-opened tooltip survives mouseenter/mouseleave and only closes
    // when focus leaves.
    fireEvent.focus(trigger);
    const focusTooltip = await screen.findByRole('tooltip');
    expect(focusTooltip).toHaveTextContent('1,250,000 tokens');
    fireEvent.mouseEnter(trigger);
    expect(document.querySelectorAll('[role="tooltip"]')).toHaveLength(1);
    expect(screen.getByRole('tooltip')).toBe(focusTooltip);
    fireEvent.mouseLeave(trigger);
    expect(screen.getByRole('tooltip')).toBe(focusTooltip);
    expect(trigger).toHaveAttribute('aria-describedby', focusTooltip.id);
    fireEvent.blur(trigger);
    expect(screen.queryByRole('tooltip')).not.toBeInTheDocument();
    expect(trigger).not.toHaveAttribute('aria-describedby');

    // A hover-opened tooltip survives focus/blur and only closes when the
    // pointer leaves.
    fireEvent.mouseEnter(trigger);
    const hoverTooltip = await screen.findByRole('tooltip');
    expect(hoverTooltip).toHaveTextContent('1,250,000 tokens');
    fireEvent.focus(trigger);
    expect(document.querySelectorAll('[role="tooltip"]')).toHaveLength(1);
    expect(screen.getByRole('tooltip')).toBe(hoverTooltip);
    fireEvent.blur(trigger);
    expect(screen.getByRole('tooltip')).toBe(hoverTooltip);
    expect(trigger).toHaveAttribute('aria-describedby', hoverTooltip.id);
    fireEvent.mouseLeave(trigger);
    expect(screen.queryByRole('tooltip')).not.toBeInTheDocument();
  });

  test('Should close on Escape and suppress until pointer re-entry or refocus', async () => {
    render(<TokenCountValue value={2_000_000} />);
    const trigger = screen.getByRole('button', {
      name: '2M (2,000,000 tokens)',
    });

    act(() => {
      trigger.focus();
    });
    expect(trigger).toHaveFocus();
    const focusedTooltip = await screen.findByRole('tooltip');
    expect(focusedTooltip).toHaveTextContent('2,000,000 tokens');

    fireEvent.keyDown(window, { key: 'Escape' });
    expect(screen.queryByRole('tooltip')).not.toBeInTheDocument();
    expect(trigger).not.toHaveAttribute('aria-describedby');
    expect(trigger).toHaveFocus();

    // Still focused after Escape; pointer re-entry re-opens the tooltip.
    fireEvent.mouseLeave(trigger);
    fireEvent.mouseEnter(trigger);
    const hoverTooltip = await screen.findByRole('tooltip');
    expect(hoverTooltip).toHaveTextContent('2,000,000 tokens');

    // Escape clears hover too; focus must move away and back to re-open.
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(screen.queryByRole('tooltip')).not.toBeInTheDocument();
    act(() => {
      trigger.blur();
    });
    act(() => {
      trigger.focus();
    });
    expect(await screen.findByRole('tooltip')).toHaveTextContent(
      '2,000,000 tokens',
    );
  });

  test('Should clean up viewport listeners and the portal on close and unmount', async () => {
    const addSpy = vi.spyOn(window, 'addEventListener');
    const removeSpy = vi.spyOn(window, 'removeEventListener');
    const view = render(<TokenCountValue value={2_000_000} />);
    const trigger = screen.getByRole('button', {
      name: '2M (2,000,000 tokens)',
    });
    const listenerTypes = ['keydown', 'scroll', 'resize'] as const;

    fireEvent.focus(trigger);
    await screen.findByRole('tooltip');
    for (const type of listenerTypes) {
      expect(
        addSpy.mock.calls.some(([eventType]) => eventType === type),
        type,
      ).toBe(true);
    }

    fireEvent.blur(trigger);
    expect(screen.queryByRole('tooltip')).not.toBeInTheDocument();
    for (const type of listenerTypes) {
      expect(
        removeSpy.mock.calls.some(([eventType]) => eventType === type),
        type,
      ).toBe(true);
    }

    addSpy.mockClear();
    removeSpy.mockClear();
    fireEvent.focus(trigger);
    await screen.findByRole('tooltip');
    view.unmount();
    expect(document.querySelectorAll('[role="tooltip"]')).toHaveLength(0);
    for (const type of listenerTypes) {
      expect(
        removeSpy.mock.calls.some(([eventType]) => eventType === type),
        type,
      ).toBe(true);
    }
  });

  test('Should clamp huge finite token values while keeping exact tooltip and accessible values', async () => {
    const cases: [number, string][] = [
      [1e21, '1,000,000,000,000,000,000,000'],
      [1e24, '1,000,000,000,000,000,000,000,000'],
      [1e30, '1,000,000,000,000,000,000,000,000,000,000'],
      [
        Number.MAX_VALUE,
        new Intl.NumberFormat('en-US').format(Number.MAX_VALUE),
      ],
    ];

    for (const [value, exact] of cases) {
      const view = render(<TokenCountValue value={value} />);
      const exactLabel = `${exact} tokens`;
      const trigger = screen.getByRole('button', {
        name: `1000000B+ (${exactLabel})`,
      });
      expect(trigger).toHaveAttribute('data-token-count', '1000000B+');
      expect(trigger).toHaveAttribute('data-token-exact', exactLabel);
      expect(trigger).not.toHaveAttribute('title');
      expect(trigger.textContent).not.toMatch(/[eE][+-]|Infinity|NaN/);
      expect(screen.getByText(`Exact value: ${exactLabel}`)).toHaveClass(
        'sr-only',
      );

      fireEvent.focus(trigger);
      const tooltip = await screen.findByRole('tooltip');
      expect(tooltip).toHaveTextContent(exactLabel);
      expect(tooltip.textContent).not.toMatch(/[eE][+-]|Infinity|NaN/);
      const rect = tooltip.getBoundingClientRect();
      expect(rect.left).toBeGreaterThanOrEqual(0);
      expect(rect.right).toBeLessThanOrEqual(window.innerWidth);
      expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(
        document.documentElement.clientWidth + 1,
      );

      fireEvent.blur(trigger);
      view.unmount();
    }
  });

  test('Should wrap and clamp the MAX_VALUE exact tooltip inside a 390px viewport', async () => {
    await page.viewport(390, 844);
    const exact = new Intl.NumberFormat('en-US').format(Number.MAX_VALUE);
    render(<TokenCountValue value={Number.MAX_VALUE} />);
    const trigger = screen.getByRole('button', {
      name: `1000000B+ (${exact} tokens)`,
    });
    act(() => {
      trigger.focus();
    });
    const tooltip = await screen.findByRole('tooltip');
    await waitFor(() => {
      expect(tooltip.getBoundingClientRect().right).toBeLessThanOrEqual(390);
    });
    const rect = tooltip.getBoundingClientRect();
    expect(rect.left).toBeGreaterThanOrEqual(0);
    expect(rect.top).toBeGreaterThanOrEqual(0);
    expect(rect.bottom).toBeLessThanOrEqual(844);
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(
      document.documentElement.clientWidth + 1,
    );
  });
});
