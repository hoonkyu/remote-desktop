import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import {ExtensionState} from 'resource:///org/gnome/shell/misc/extensionUtils.js';
import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import GObject from 'gi://GObject';
import Meta from 'gi://Meta';
import St from 'gi://St';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';

const xml = `<node><interface name="org.example.RdCurtain">
  <method name="Start"><arg type="s" direction="out"/></method>
  <method name="Pulse"><arg type="s" direction="in"/><arg type="u" direction="out"/><arg type="u" direction="out"/></method>
  <method name="Covers"><arg type="s" direction="in"/><arg type="u" direction="in"/><arg type="u" direction="in"/><arg type="b" direction="out"/></method>
  <method name="Stop"><arg type="s" direction="in"/></method>
</interface></node>`;

const Curtain = GObject.registerClass(class RdLocalCurtain extends St.Widget {
    vfunc_paint(ctx) {
        const target = ctx.get_framebuffer();
        const views = this.peek_stage_views();
        if (views.length && !views.some(v => v.get_framebuffer() === target)) {
            target.flush();
            this.captures++;
            return;
        }
        super.vfunc_paint(ctx);
        this.paints++;
    }
});

export default class RdCurtainExtension extends Extension {
    enable() {
        if (this.service)
            return;
        this.service = Gio.DBusExportedObject.wrapJSObject(xml, this);
        this.service.export(Gio.DBus.session, '/org/example/RdCurtain');
    }

    Start() {
        if (this.actor)
            throw new Error('Already active');
        this.token = GLib.uuid_string_random();
        this.until = GLib.get_monotonic_time() + 5000000;
        this.actor = new Curtain({
            name: 'LocalPrivacyNotice', reactive: false,
            width: Math.max(4096, global.stage.width),
            height: Math.max(2160, global.stage.height),
            style: 'background-color: #12283a;',
            layout_manager: new Clutter.FixedLayout(),
        });
        this.actor.paints = this.actor.captures = 0;
        this.nextRedraw = 0;
        for (let i = 0; i < global.display.get_n_monitors(); i++) {
            const {x, y, width, height} = global.display.get_monitor_geometry(i);
            const panel = new St.Widget({
                x, y, width, height,
                layout_manager: new Clutter.BinLayout(),
            });
            panel.add_child(new St.Label({
                text: 'Remote control active     ·     On-site screen protected\n\nEmergency release   F12     ·     Releases automatically on disconnect',
                style: `color: white; font-size: ${Math.min(26, Math.floor(width / 22))}px;`,
                x_align: Clutter.ActorAlign.CENTER, y_align: Clutter.ActorAlign.CENTER,
            }));
            this.actor.add_child(panel);
            if (global.display.get_n_monitors() === 1)
                this.notice = panel;
        }
        global.stage.add_child(this.actor);
        this.escape = global.stage.connect('captured-event', (_stage, event) => {
            if (event.type() === Clutter.EventType.KEY_PRESS &&
                event.get_key_symbol() === Clutter.KEY_F12)
                this.clear();
            return Clutter.EVENT_PROPAGATE;
        });
        this.timer = GLib.timeout_add(GLib.PRIORITY_DEFAULT, 150, () => {
            const now = GLib.get_monotonic_time();
            if (now >= this.until ||
                this.actor.width < global.stage.width ||
                this.actor.height < global.stage.height) {
                this.timer = 0;
                this.clear();
                return GLib.SOURCE_REMOVE;
            }
            if (this.notice && (this.notice.width !== global.stage.width ||
                this.notice.height !== global.stage.height))
                this.notice.set_size(global.stage.width, global.stage.height);
            if (global.stage.get_last_child() !== this.actor)
                global.stage.set_child_above_sibling(this.actor, null);
            return GLib.SOURCE_CONTINUE;
        });
        if (!Meta.is_wayland_compositor()) {
            try {
                Meta.disable_unredirect_for_display(global.display);
                this.holdCompositor = true;
            } catch (error) {
                this.clear();
                throw error;
            }
        }
        return this.token;
    }

    Pulse(id) {
        if (!this.actor || this.token !== id)
            throw new Error('Not active');
        const now = GLib.get_monotonic_time();
        this.until = now + 5000000;
        if (!this.actor.paints || !this.actor.captures || now >= this.nextRedraw) {
            this.actor.queue_redraw();
            this.nextRedraw = now + 400000;
        }
        return [this.actor.paints, this.actor.captures];
    }

    Covers(id, width, height) {
        return !!this.actor && this.token === id && !!this.notice &&
            global.display.get_n_monitors() === 1 &&
            global.stage.get_last_child() === this.actor &&
            this.actor.width >= 4096 && this.actor.height >= 2160 &&
            global.stage.width === width && global.stage.height === height;
    }

    Stop(id) {
        if (this.token === id)
            this.clear();
    }

    clear() {
        if (this.timer)
            GLib.Source.remove(this.timer);
        this.timer = 0;
        if (this.escape)
            global.stage.disconnect(this.escape);
        this.escape = 0;
        if (this.holdCompositor) {
            this.holdCompositor = false;
            Meta.enable_unredirect_for_display(global.display);
        }
        this.actor?.destroy();
        this.notice = null;
        this.actor = null;
        this.token = null;
    }

    disable() {
        if (this.actor && Main.extensionManager.lookup(this.uuid)?.state === ExtensionState.ACTIVE) {
            console.log('RD Web: preserving active curtain during extension reordering');
            return;
        }
        if (this.actor)
            console.log('RD Web: curtain disabled during protected session');
        this.clear();
        this.service.unexport();
        this.service = null;
    }
}
