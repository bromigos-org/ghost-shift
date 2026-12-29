// noVNC's RFB as the live view uses it, for deskview/tests/test_view_screen.py and test_view_paste.py:
// each screen is recorded; like the real one, `connect` and `disconnect` arrive later, as events, never
// inside the call. Keys and clipboard text it is given are recorded per screen (`sent`), as the real one
// would put them on the VNC socket, and dropped when the screen is view-only, as the real one does.
export default class RFB extends EventTarget {
  constructor(target, url, options) {
    super();
    this.url = url;
    this.open = true;
    this.viewOnly = false;
    this.sent = [];
    globalThis.screens.push(this);
    // `rfbSays` (test_view_screen.py): a screen server that never greets, or that wants a password.
    const says = globalThis.rfbSays || 'connect';
    if (says === 'nothing') return;
    setTimeout(() => { if (!this.open) return; if (says === 'disconnect') this.open = false; this.dispatchEvent(new Event(says)); }, 0);
  }
  sendKey(keysym, code, down) {
    if (!this.open || this.viewOnly) return;
    if (down === undefined) { this.sendKey(keysym, code, true); this.sendKey(keysym, code, false); return; }
    this.sent.push(['key', keysym, down]);
  }
  clipboardPasteFrom(text) {
    if (!this.open || this.viewOnly) return;
    this.sent.push(['clipboard', text]);
  }
  focus() {}
  disconnect() {
    if (!this.open) return;
    this.open = false;
    setTimeout(() => this.dispatchEvent(new Event('disconnect')), 0);
  }
}
