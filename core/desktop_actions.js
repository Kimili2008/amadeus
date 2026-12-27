// JavaScript for Automation. Window-server order selects the frontmost eligible window.
// Match both its process and its bounds before moving it through Accessibility.
ObjC.import('CoreGraphics');
function run([action, body]) {
  const data = JSON.parse(body);
  if (action === 'notify') {
    const app = Application.currentApplication();
    app.includeStandardAdditions = true;
    app.displayNotification(data.text, { withTitle: 'Anagno' });
    return 'ok';
  }
  const events = Application('System Events');
  const windows = ObjC.deepUnwrap($.CGWindowListCopyWindowInfo(17, 0));
  for (const item of windows) {
    if (item.kCGWindowLayer !== 0 || ['Amadeus', 'Anagno', 'Dock', 'Window Server'].includes(item.kCGWindowOwner)) continue;
    if (action === 'window_restore' && (item.kCGWindowNumber !== data.id || item.kCGWindowOwnerPID !== data.pid)) continue;
    const process = events.applicationProcesses.whose({ unixId: item.kCGWindowOwnerPID }).first();
    const b = item.kCGWindowBounds;
    const matches = process.windows().filter(w => {
      try {
        const [x, y] = w.position(), [width, height] = w.size();
        return w.subrole() === 'AXStandardWindow' && !w.attributes.byName('AXFullScreen').value()
          && Math.abs(b.X - x) < 2 && Math.abs(b.Y - y) < 2
          && Math.abs(b.Width - width) < 2 && Math.abs(b.Height - height) < 2;
      } catch (_) { return false; }
    });
    if (matches.length !== 1) continue;
    const w = matches[0];
    if (action === 'window_restore') {
      w.position = data.position;
      return 'ok';
    }
    if (action !== 'dismiss_window') return 'unknown_action';
    const position = w.position();
    const displays = Ref(), count = Ref();
    if ($.CGGetDisplaysWithPoint($.CGPointMake(b.X + b.Width / 2, b.Y + b.Height / 2), 1, displays, count) || !count[0]) continue;
    w.position = [$.CGDisplayBounds(displays[0]).origin.x - b.Width + 40, position[1]];
    return JSON.stringify({ id: item.kCGWindowNumber, pid: item.kCGWindowOwnerPID, position });
  }
  return action === 'window_restore' ? 'window_gone' : 'no_window_to_dismiss';
}
