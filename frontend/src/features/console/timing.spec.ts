import { reconnectDelay, timing } from './timing';

describe('Console timing', () => {
  test('Should use bounded exponential backoff starting at 1s', () => {
    expect(timing.reconnectBaseMs).toBe(1000);
    expect(timing.reconnectMaxMs).toBe(4000);
    expect(reconnectDelay(0)).toBe(1000);
    expect(reconnectDelay(1)).toBe(2000);
    expect(reconnectDelay(2)).toBe(4000);
    expect(reconnectDelay(3)).toBe(4000);
    expect(reconnectDelay(10)).toBe(4000);
    expect(reconnectDelay(-1)).toBe(1000);
  });
});
