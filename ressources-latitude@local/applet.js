const Applet = imports.ui.applet;
const Settings = imports.ui.settings;
const { Clutter, Gio, GLib } = imports.gi;
const ByteArray = imports.byteArray;

const INTERVAL = 1;
const HWMON = "/sys/class/hwmon";
const UDISKS = "org.freedesktop.UDisks2";
const ATA = UDISKS + ".Drive.Ata";

function udisksCall(path, iface, method, args, request) {
    return new Promise(resolve => {
        Gio.DBus.system.call(UDISKS, path, iface, method, args, null,
            Gio.DBusCallFlags.NONE, 4500, request, (bus, result) => {
                try {
                    resolve(bus.call_finish(result).deep_unpack()[0]);
                } catch {
                    resolve(null);
                }
            });
    });
}

function smartTemperature(properties) {
    const measured = properties?.SmartUpdated?.unpack();
    const kelvin = properties?.SmartTemperature?.unpack();
    if (!measured || !Number.isFinite(kelvin) || kelvin <= 0)
        return null;
    return { celsius: Math.round(kelvin - 273.15), measured };
}

async function externalSsd(request) {
    const root = "/org/freedesktop/UDisks2";
    const objects = await udisksCall(root, "org.freedesktop.DBus.ObjectManager", "GetManagedObjects", null, request);
    if (!objects || request.is_cancelled())
        return null;
    const candidates = Object.entries(objects).filter(([, interfaces]) =>
        interfaces[UDISKS + ".Drive"]?.ConnectionBus?.unpack() === "usb" &&
        interfaces[UDISKS + ".Drive"]?.RotationRate?.unpack() === 0
    );
    const preferred = Object.values(objects).map(interfaces => interfaces[UDISKS + ".Block"])
        .find(block => block?.IdLabel?.unpack() === "CLE USB")?.Drive?.unpack();
    const found = candidates.find(([path]) => path === preferred) || (candidates.length === 1 ? candidates[0] : null);
    if (!found)
        return null;
    const [path, interfaces] = found;
    const disk = Object.values(objects).find(item => !item[UDISKS + ".Partition"] &&
        item[UDISKS + ".Block"]?.Drive?.unpack() === path)?.[UDISKS + ".Block"];
    const raw = disk?.Device?.deep_unpack();
    const devicePath = raw ? ByteArray.toString(Uint8Array.from(raw)).replace(/\0+$/, "") : "";
    const device = devicePath.match(/^\/dev\/([\w-]+)$/)?.[1];
    if (!device)
        return null;
    let reading = null;
    if (interfaces[ATA]?.SmartEnabled?.unpack()) {
        const args = new GLib.Variant("(a{sv})", [{
            "nowakeup": new GLib.Variant("b", true),
            "auth.no_user_interaction": new GLib.Variant("b", true),
        }]);
        await udisksCall(path, ATA, "SmartUpdate", args, request);
        const live = await udisksCall(path, "org.freedesktop.DBus.Properties", "GetAll",
            new GLib.Variant("(s)", [ATA]), request);
        reading = smartTemperature(live || interfaces[ATA]);
    }
    const model = interfaces[UDISKS + ".Drive"].Model?.unpack() || "SSD externe";
    return { reading, model, device };
}

function readText(path, request) {
    return new Promise(resolve => {
        const file = Gio.File.new_for_path(path);
        file.load_contents_async(request, (source, result) => {
            try {
                const [ok, bytes] = source.load_contents_finish(result);
                resolve(ok ? ByteArray.toString(bytes) : null);
            } catch {
                resolve(null);
            }
        });
    });
}

function listNames(path) {
    let entries;
    try {
        entries = Gio.File.new_for_path(path).enumerate_children("standard::name", 0, null);
        const names = [];
        for (let entry = entries.next_file(null); entry; entry = entries.next_file(null))
            names.push(entry.get_name());
        return names.sort();
    } catch {
        return [];
    } finally {
        if (entries)
            entries.close(null);
    }
}

async function findCpuSensor(request) {
    for (const name of listNames(HWMON)) {
        const chip = `${HWMON}/${name}`;
        if (request.is_cancelled())
            return null;
        const driver = (await readText(`${chip}/name`, request))?.trim();
        if (driver !== "coretemp" && driver !== "k10temp")
            continue;
        const sensors = listNames(chip).filter(file => /^temp\d+_input$/.test(file));
        for (const input of sensors) {
            const label = (await readText(`${chip}/${input.replace(/_input$/, "_label")}`, request))?.trim();
            if (driver === "coretemp" ? label?.startsWith("Package id") : label === "Tdie")
                return `${chip}/${input}`;
        }
        if (driver === "coretemp" && sensors.length)
            return `${chip}/${sensors[0]}`;
    }
    return null;
}

function cpuCounters(text) {
    const line = text?.split("\n", 1)[0].trim().split(/\s+/);
    if (!line || line[0] !== "cpu" || line.length < 9)
        return null;
    const times = line.slice(1, 9).map(Number);
    if (times.some(time => !Number.isFinite(time)))
        return null;
    return { total: times.reduce((sum, time) => sum + time, 0), idle: times[3] + times[4] };
}

function cpuPercentage(previous, current) {
    if (!previous || !current || current.total <= previous.total)
        return "—";
    const total = current.total - previous.total;
    const idle = current.idle - previous.idle;
    return Math.round(Math.max(0, Math.min(100, 100 * (total - idle) / total)));
}

function memory(text) {
    const total = Number(text?.match(/^MemTotal:\s+(\d+)\s+kB/m)?.[1]);
    const available = Number(text?.match(/^MemAvailable:\s+(\d+)\s+kB/m)?.[1]);
    if (!(total > 0 && available >= 0 && available <= total))
        return null;
    const used = total - available;
    return { percentage: Math.round(100 * used / total), used: used / 1048576, total: total / 1048576 };
}

function processStart(stat) {
    return stat?.slice(stat.lastIndexOf(") ") + 2).trim().split(/\s+/)[19];
}

function ioBytes(text) {
    const read = Number(text?.match(/^read_bytes:\s+(\d+)$/m)?.[1]);
    const write = Number(text?.match(/^write_bytes:\s+(\d+)$/m)?.[1]);
    return Number.isSafeInteger(read) && Number.isSafeInteger(write) ? { read, write } : null;
}

function diskBytes(text) {
    const fields = text?.trim().split(/\s+/);
    const read = Number(fields?.[2]);
    const write = Number(fields?.[6]);
    if (!Number.isSafeInteger(read) || !Number.isSafeInteger(write))
        return null;
    return { read: read * 512, write: write * 512 };
}

async function diskSample(device, request) {
    if (!device)
        return null;
    const root = `/sys/class/block/${device}`;
    const [stat, sequence] = await Promise.all([
        readText(`${root}/stat`, request), readText(`${root}/diskseq`, request),
    ]);
    const counters = diskBytes(stat);
    return counters ? { ...counters, time: GLib.get_monotonic_time(), id: `${device}:${sequence?.trim() || ""}` } : null;
}

function processExecutable(pid, request) {
    return new Promise(resolve => {
        const file = Gio.File.new_for_path(`/proc/${pid}/exe`);
        file.query_info_async("standard::symlink-target", Gio.FileQueryInfoFlags.NOFOLLOW_SYMLINKS,
            GLib.PRIORITY_DEFAULT, request, (source, result) => {
                try {
                    resolve(source.query_info_finish(result).get_symlink_target());
                } catch {
                    resolve(null);
                }
            });
    });
}

async function findAiServer(user, request) {
    try {
        const process = Gio.Subprocess.new(
            ["/usr/bin/pgrep", "-a", "-u", String(user), "-x", "ollama"],
            Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_SILENCE,
        );
        const output = await new Promise(resolve => {
            process.communicate_utf8_async(null, request, (source, result) => {
                try {
                    const [ok, stdout] = source.communicate_utf8_finish(result);
                    resolve(ok ? stdout : "");
                } catch {
                    resolve("");
                }
            });
        });
        const pid = output.split("\n").map(line => line.match(/^([1-9]\d*) .+\/IA Latitude\/runtime\/bin\/ollama serve$/))
            .find(Boolean)?.[1];
        const started = pid ? processStart(await readText(`/proc/${pid}/stat`, request)) : null;
        return started ? { pid, started } : null;
    } catch {
        return null;
    }
}

async function aiCounters(request, known, discover) {
    const user = new Gio.Credentials().get_unix_user();
    const runtime = GLib.getenv("XDG_RUNTIME_DIR") || "/tmp";
    const marker = await readText(`${runtime}/ia-latitude-${user}/transfert.pid`, request);
    const match = marker?.trim().match(/^([1-9]\d*) (\d+)$/);
    if (request.is_cancelled())
        return null;
    const server = match ? { pid: match[1], started: match[2] } :
        known || (discover ? await findAiServer(user, request) : null);
    if (!server || request.is_cancelled())
        return null;

    const { pid, started } = server;
    const root = `/proc/${pid}`;
    const [stat, command, io] = await Promise.all([
        readText(`${root}/stat`, request), readText(`${root}/cmdline`, request),
        readText(`${root}/io`, request),
    ]);
    const exe = command?.split("\0", 1)[0];
    if (processStart(stat) !== started || !exe?.endsWith("/runtime/bin/ollama"))
        return null;

    const total = ioBytes(io);
    if (!total)
        return { server, unavailable: true };
    const threads = listNames(`${root}/task`).filter(name => /^\d+$/.test(name));
    const children = await Promise.all(threads.map(thread => readText(`${root}/task/${thread}/children`, request)));
    const pids = new Set(children.join(" ").match(/[1-9]\d*/g) || []);
    const runtimeRoot = exe.slice(0, -"/bin/ollama".length);
    const binaries = new Set([exe, `${runtimeRoot}/lib/ollama/llama-server`, `${runtimeRoot}/bin/llama-server`]);
    const runners = await Promise.all([...pids].map(async child => {
        const executable = await processExecutable(child, request);
        return binaries.has(executable) ? ioBytes(await readText(`/proc/${child}/io`, request)) : null;
    }));
    for (const runner of runners) {
        if (runner) {
            total.read += runner.read;
            total.write += runner.write;
        }
    }
    return { server, id: `${pid}:${started}`, time: GLib.get_monotonic_time(), ...total };
}

function aiRates(previous, counters) {
    if (!previous || previous.id !== counters.id || counters.time <= previous.time)
        return { previous: counters, read: null, write: null };
    const seconds = (counters.time - previous.time) / 1000000;
    // Le serveur peut récupérer les compteurs d’un moteur qui se termine.
    const read = Math.max(previous.read, counters.read);
    const write = Math.max(previous.write, counters.write);
    return {
        previous: { ...counters, read, write },
        read: (read - previous.read) / seconds,
        write: (write - previous.write) / seconds,
    };
}

function formatRate(bytes) {
    if (bytes === null)
        return "—";
    return (bytes / 1048576).toFixed(1).replace(".", ",");
}

class ResourcesApplet extends Applet.TextApplet {
    constructor(orientation, panelHeight, instanceId) {
        super(orientation, panelHeight, instanceId);
        this.set_applet_label("CPU — · RAM — · —°C · IA —");
        this.set_applet_tooltip("Mesures du CPU et de la mémoire");
        this.timer = 0;
        this.request = null;
        this.settings = new Settings.AppletSettings(this, "ressources-latitude@local", instanceId);
        this.settings.bind("customize-color", "customizeColor", this.updateColor);
        this.settings.bind("text-color", "textColor", this.updateColor);
        this.updateColor();
    }

    updateColor() {
        let style = "font-size: 0.8em;";
        if (this.customizeColor && typeof this.textColor === "string") {
            const [valid, color] = Clutter.Color.from_string(this.textColor);
            if (valid)
                style += ` color: rgb(${color.red}, ${color.green}, ${color.blue});`;
        }
        this._applet_label.set_style(style);
    }

    on_applet_clicked() {
        this.configureApplet();
    }

    on_applet_added_to_panel() {
        this.previous = null;
        this.previousIo = null;
        this.aiServer = null;
        this.nextAiSearch = 0;
        this.ssd = null;
        this.previousDisk = null;
        this.nextSsdRead = 0;
        this.volumes = Gio.VolumeMonitor.get();
        this.ssdSignals = ["drive-connected", "drive-disconnected", "mount-added", "mount-removed"].map(
            event => this.volumes.connect(event, () => {
                this.nextSsdRead = 0;
                this.previousDisk = null;
            }));
        this.sensor = null;
        this.request = new Gio.Cancellable();
        this.refresh(this.request);
    }

    on_applet_removed_from_panel() {
        if (this.timer) {
            GLib.source_remove(this.timer);
            this.timer = 0;
        }
        this.request?.cancel();
        this.request = null;
        for (const signal of this.ssdSignals || [])
            this.volumes.disconnect(signal);
        this.settings.finalize();
    }

    async temperature(request) {
        const sensor = this.sensor || await findCpuSensor(request);
        if (!sensor || request.is_cancelled())
            return null;
        const text = await readText(sensor, request);
        if (request.is_cancelled())
            return null;
        const value = Number.parseInt(text, 10);
        this.sensor = Number.isFinite(value) ? sensor : null;
        return this.sensor ? Math.round(value / 1000) : null;
    }

    async refresh(request) {
        try {
            const now = GLib.get_monotonic_time();
            if (now >= this.nextSsdRead) {
                this.nextSsdRead = now + 60000000;
                externalSsd(request).then(reading => {
                    if (!request.is_cancelled())
                        this.ssd = reading;
                }).catch(error => {
                    if (!request.is_cancelled())
                        global.logError(error);
                });
            }
            const discover = !this.aiServer && now >= this.nextAiSearch;
            if (discover)
                this.nextAiSearch = now + 6000000;
            const [cpuText, memText, temp, io, disk] = await Promise.all([
                readText("/proc/stat", request), readText("/proc/meminfo", request),
                this.temperature(request), aiCounters(request, this.aiServer, discover),
                diskSample(this.ssd?.device, request),
            ]);
            if (request.is_cancelled())
                return;
            this.aiServer = io?.server || null;
            const current = cpuCounters(cpuText);
            const cpu = cpuPercentage(this.previous, current);
            this.previous = current;
            const ram = memory(memText);
            const cpuLabel = cpu === "—" ? "—" : `${cpu} %`;
            const ramLabel = ram ? `${ram.percentage} %` : "—";
            const tempLabel = temp === null ? "— °C" : `${temp} °C`;
            let aiLabel = "IA à l’arrêt";
            let aiDetail = "IA Latitude à l’arrêt";
            if (io?.unavailable) {
                this.previousIo = null;
                aiLabel = "IA E/S —";
                aiDetail = "Compteurs de stockage de l’IA indisponibles";
            } else if (io) {
                const rates = aiRates(this.previousIo, io);
                this.previousIo = rates.previous;
                const read = formatRate(rates.read);
                const write = formatRate(rates.write);
                aiLabel = `IA ↓${read} ↑${write} Mio/s`;
                aiDetail = `Stockage attribué à IA Latitude · lecture ${read} Mio/s, écriture ${write} Mio/s`;
            } else {
                this.previousIo = null;
            }
            let ssdLabel = "";
            let ssdDetail = "";
            if (disk && this.ssd) {
                const speeds = aiRates(this.previousDisk, disk);
                this.previousDisk = speeds.previous;
                const read = formatRate(speeds.read);
                const write = formatRate(speeds.write);
                const reading = this.ssd.reading;
                const temperature = reading ? ` ${reading.celsius}°C` : "";
                ssdLabel = ` · SSD${temperature} ↓${read} ↑${write} Mio/s`;
                const smart = reading ? ` · ${reading.celsius} °C (SMART, ${new Date(reading.measured * 1000).toLocaleTimeString()})` : "";
                ssdDetail = `\n${this.ssd.model}${smart}\nSSD total · lecture ${read} Mio/s, écriture ${write} Mio/s`;
            } else {
                this.previousDisk = null;
            }
            this.set_applet_label(
                `CPU ${cpuLabel.replace(" %", "%")} · RAM ${ramLabel.replace(" %", "%")} · ${tempLabel.replace(" °C", "°C")}${ssdLabel} · ${aiLabel}`
            );
            const ramDetail = ram ? `${ram.used.toFixed(1)} / ${ram.total.toFixed(1)} Gio`.replace(/\./g, ",") : "indisponible";
            this.set_applet_tooltip(
                `Utilisation du CPU · ${cpuLabel}\nMémoire vive · ${ramDetail}\nTempérature du CPU · ${tempLabel}${ssdDetail}\n${aiDetail}`
            );
        } catch (error) {
            if (!request.is_cancelled())
                global.logError(error);
        } finally {
            if (!request.is_cancelled()) {
                this.timer = GLib.timeout_add(GLib.PRIORITY_DEFAULT, INTERVAL * 1000, () => {
                    this.timer = 0;
                    this.refresh(request);
                    return GLib.SOURCE_REMOVE;
                });
            }
        }
    }
}

function main(metadata, orientation, panelHeight, instanceId) {
    return new ResourcesApplet(orientation, panelHeight, instanceId);
}
