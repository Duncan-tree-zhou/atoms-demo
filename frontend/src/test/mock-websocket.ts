type MessageListener = (event: MessageEvent) => void;
type CloseListener = (event: CloseEvent) => void;
type OpenListener = (event: Event) => void;
type ErrorListener = (event: Event) => void;

export class MockWebSocket {
  static readonly CONNECTING = 0;
  static readonly OPEN = 1;
  static readonly CLOSING = 2;
  static readonly CLOSED = 3;
  static instances: MockWebSocket[] = [];

  static reset() {
    MockWebSocket.instances = [];
  }

  static latest(): MockWebSocket | undefined {
    return MockWebSocket.instances.at(-1);
  }

  readonly url: string;
  readyState = MockWebSocket.CONNECTING;
  readonly sent: string[] = [];
  closedByClient = false;
  onopen: OpenListener | null = null;
  onmessage: MessageListener | null = null;
  onclose: CloseListener | null = null;
  onerror: ErrorListener | null = null;

  constructor(url: string | URL) {
    this.url = String(url);
    MockWebSocket.instances.push(this);
  }

  simulateOpen() {
    this.readyState = MockWebSocket.OPEN;
    this.onopen?.(new Event('open'));
  }

  emit(frame: unknown) {
    const data = typeof frame === 'string' ? frame : JSON.stringify(frame);
    this.onmessage?.(new MessageEvent('message', { data }));
  }

  emitMany(frames: unknown[]) {
    for (const frame of frames) this.emit(frame);
  }

  serverClose() {
    this.readyState = MockWebSocket.CLOSED;
    this.onclose?.(new CloseEvent('close', { code: 1006 }));
  }

  // Mirrors the contract close race: the server sends a final frame (e.g.
  // session_deleted) and immediately closes the connection.
  emitAndServerClose(frame: unknown) {
    this.emit(frame);
    this.serverClose();
  }

  send(data: string) {
    if (this.readyState !== MockWebSocket.OPEN) {
      throw new Error('WebSocket is not open');
    }
    this.sent.push(data);
  }

  close() {
    this.closedByClient = true;
    this.readyState = MockWebSocket.CLOSED;
  }

  parseSent(): unknown[] {
    return this.sent.map((item) => JSON.parse(item) as unknown);
  }
}
