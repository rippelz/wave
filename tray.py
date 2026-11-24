"""System tray icon for wave (StatusNotifierItem + a small com.canonical.dbusmenu), using only Gio.

Left click: show / hide the window.  Right click: Show wave, Play/Pause, Next, Previous, Quit.
"""
import os
from gi.repository import Gio, GLib

SNI_XML = '''<node><interface name="org.kde.StatusNotifierItem">
 <property name="Category" type="s" access="read"/><property name="Id" type="s" access="read"/>
 <property name="Title" type="s" access="read"/><property name="Status" type="s" access="read"/>
 <property name="IconName" type="s" access="read"/><property name="IconThemePath" type="s" access="read"/>
 <property name="ToolTip" type="(sa(iiay)ss)" access="read"/><property name="ItemIsMenu" type="b" access="read"/>
 <property name="Menu" type="o" access="read"/><property name="WindowId" type="i" access="read"/>
 <method name="Activate"><arg type="i" direction="in"/><arg type="i" direction="in"/></method>
 <method name="SecondaryActivate"><arg type="i" direction="in"/><arg type="i" direction="in"/></method>
 <method name="ContextMenu"><arg type="i" direction="in"/><arg type="i" direction="in"/></method>
 <method name="Scroll"><arg type="i" direction="in"/><arg type="s" direction="in"/></method>
 <signal name="NewTitle"/><signal name="NewIcon"/><signal name="NewToolTip"/><signal name="NewStatus"><arg type="s"/></signal>
</interface></node>'''

MENU_XML = '''<node><interface name="com.canonical.dbusmenu">
 <property name="Version" type="u" access="read"/><property name="TextDirection" type="s" access="read"/>
 <property name="Status" type="s" access="read"/><property name="IconThemePath" type="as" access="read"/>
 <method name="GetLayout"><arg type="i" direction="in"/><arg type="i" direction="in"/><arg type="as" direction="in"/>
  <arg type="u" direction="out"/><arg type="(ia{sv}av)" direction="out"/></method>
 <method name="GetGroupProperties"><arg type="ai" direction="in"/><arg type="as" direction="in"/><arg type="a(ia{sv})" direction="out"/></method>
 <method name="GetProperty"><arg type="i" direction="in"/><arg type="s" direction="in"/><arg type="v" direction="out"/></method>
 <method name="Event"><arg type="i" direction="in"/><arg type="s" direction="in"/><arg type="v" direction="in"/><arg type="u" direction="in"/></method>
 <method name="EventGroup"><arg type="a(isvu)" direction="in"/><arg type="ai" direction="out"/></method>
 <method name="AboutToShow"><arg type="i" direction="in"/><arg type="b" direction="out"/></method>
 <method name="AboutToShowGroup"><arg type="ai" direction="in"/><arg type="ai" direction="out"/><arg type="ai" direction="out"/></method>
 <signal name="LayoutUpdated"><arg type="u"/><arg type="i"/></signal>
 <signal name="ItemsPropertiesUpdated"><arg type="a(ia{sv})"/><arg type="a(ias)"/></signal>
</interface></node>'''

V = GLib.Variant


class Tray:
    def __init__(self, on_toggle, actions, title_fn):
        """on_toggle(): left click. actions: [(label_fn or str, callback) | None for a separator]."""
        self.on_toggle, self.actions, self.title_fn = on_toggle, actions, title_fn
        self.conn = None
        self.rev = 1
        self.name = f'org.kde.StatusNotifierItem-{os.getpid()}-1'
        self.theme = os.path.expanduser('~/.local/share/icons')
        Gio.bus_own_name(Gio.BusType.SESSION, self.name, Gio.BusNameOwnerFlags.NONE, self._on_bus, None, None)
        # re-register if the tray host (watcher) restarts
        Gio.bus_watch_name(Gio.BusType.SESSION, 'org.kde.StatusNotifierWatcher', Gio.BusNameWatcherFlags.NONE,
                           lambda *a: self._register(), None)

    # ---- D-Bus plumbing
    def _on_bus(self, conn, name):
        self.conn = conn
        sni = Gio.DBusNodeInfo.new_for_xml(SNI_XML).interfaces[0]
        menu = Gio.DBusNodeInfo.new_for_xml(MENU_XML).interfaces[0]
        conn.register_object('/StatusNotifierItem', sni, self._sni_call, self._sni_get, None)
        conn.register_object('/MenuBar', menu, self._menu_call, self._menu_get, None)
        self._register()

    def _register(self):
        if not self.conn: return
        self.conn.call('org.kde.StatusNotifierWatcher', '/StatusNotifierWatcher', 'org.kde.StatusNotifierWatcher',
                       'RegisterStatusNotifierItem', V('(s)', (self.name,)), None, Gio.DBusCallFlags.NONE, -1, None, None)

    def _sni_get(self, conn, sender, path, iface, prop):
        title = self.title_fn() or 'wave'
        return {
            'Category': V('s', 'ApplicationStatus'), 'Id': V('s', 'wave'), 'Title': V('s', title),
            'Status': V('s', 'Active'), 'IconName': V('s', 'wave'), 'IconThemePath': V('s', self.theme),
            'ToolTip': V('(sa(iiay)ss)', ('wave', [], 'wave', title)), 'ItemIsMenu': V('b', False),
            'Menu': V('o', '/MenuBar'), 'WindowId': V('i', 0),
        }.get(prop)

    def _sni_call(self, conn, sender, path, iface, method, params, inv):
        if method in ('Activate', 'SecondaryActivate'):
            GLib.idle_add(lambda: (self.on_toggle(), False)[1])
        inv.return_value(None)

    def update(self):
        """Song changed: refresh the tooltip and the menu labels."""
        if not self.conn: return
        for sig in ('NewTitle', 'NewToolTip'):
            self.conn.emit_signal(None, '/StatusNotifierItem', 'org.kde.StatusNotifierItem', sig, None)
        self.rev += 1
        self.conn.emit_signal(None, '/MenuBar', 'com.canonical.dbusmenu', 'LayoutUpdated', V('(ui)', (self.rev, 0)))

    # ---- menu
    def _items(self):
        out = []
        for i, a in enumerate(self.actions, start=1):
            if a is None:
                out.append((i, {'type': V('s', 'separator')}))
            else:
                label = a[0]() if callable(a[0]) else a[0]
                out.append((i, {'label': V('s', label), 'enabled': V('b', True), 'visible': V('b', True)}))
        return out

    def _layout(self):
        kids = [V('(ia{sv}av)', (i, props, [])) for i, props in self._items()]
        return (0, {'children-display': V('s', 'submenu')}, kids)

    def _menu_get(self, conn, sender, path, iface, prop):
        return {'Version': V('u', 3), 'TextDirection': V('s', 'ltr'), 'Status': V('s', 'normal'),
                'IconThemePath': V('as', [self.theme])}.get(prop)

    def _menu_call(self, conn, sender, path, iface, method, params, inv):
        if method == 'GetLayout':
            inv.return_value(V('(u(ia{sv}av))', (self.rev, self._layout())))
        elif method == 'GetGroupProperties':
            ids = params.unpack()[0]
            inv.return_value(V('(a(ia{sv}))', ([x for x in self._items() if not ids or x[0] in ids],)))
        elif method == 'GetProperty':
            i, name = params.unpack()
            props = dict(self._items()).get(i, {})
            inv.return_value(V('(v)', (props.get(name, V('s', '')),)))
        elif method in ('Event', 'EventGroup'):
            evs = [params.unpack()[:2]] if method == 'Event' else [(e[0], e[1]) for e in params.unpack()[0]]
            for i, kind in evs:
                if kind == 'clicked' and 1 <= i <= len(self.actions) and self.actions[i - 1]:
                    cb = self.actions[i - 1][1]
                    GLib.idle_add(lambda cb=cb: (cb(), False)[1])
            inv.return_value(None if method == 'Event' else V('(ai)', ([],)))
        elif method == 'AboutToShow':
            inv.return_value(V('(b)', (False,)))
        elif method == 'AboutToShowGroup':
            inv.return_value(V('(aiai)', ([], [])))
        else:
            inv.return_value(None)
