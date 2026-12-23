#!/usr/bin/env python3
"""nesflash - outil Linux pour le « Flashkit for Classic NES Systems » (KY Technology).

USB 0483:5751, port série virtuel (/dev/ttyACM*). Python 3 seul, rien à installer.
Protocole reconstitué à partir de nes_flash_20250304.exe.

  python3 nesflash.py detect
  python3 nesflash.py info
  python3 nesflash.py dump sortie.nes
  python3 nesflash.py flash jeu.nes        (boot.bin à côté de ce script)
  python3 nesflash.py read-save partie.sav
  python3 nesflash.py write-save partie.sav
  python3 nesflash.py extract-boot nes_flash_20250304.exe   (recrée boot.bin)

Trame envoyée : 64 octets = 55 CMD adresse(2) longueur(2) données(58 max)
  00 lecture | 02 écriture bus | 03 adresses de déverrouillage flash
  04 programmation flash | 80 réinitialisation | 81 identification
Réponse : 4 octets (acquittement), les données lues, ou 64 octets pour 81.
"""
import argparse
import fcntl
import glob
import os
import select
import sys
import termios
import time
import zlib

USB_ID = ("0483", "5751")
CHUNK = 58
BANK = 0x8000
MAX_ROM = 0xC0000              # limite du logiciel d'origine : 768 Kio
SAVE_SIZE = 0x2000
MAPPERS = {0: "NROM", 1: "MMC1", 2: "UxROM", 3: "CNROM", 4: "MMC3", 7: "AxROM"}
BOOT_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "boot.bin")
BOOT_OFFSET, BOOT_SIZE, BOOT_CRC = 0x92F8E8, 0x1000, 0x0486F602


class FlashError(Exception):
    pass


def find_port():
    for tty in sorted(glob.glob("/sys/class/tty/ttyACM*")):
        usb = os.path.dirname(os.path.realpath(tty + "/device"))
        try:
            ids = tuple(open(f"{usb}/{n}").read().strip() for n in ("idVendor", "idProduct"))
        except OSError:
            continue
        if ids == USB_ID:
            return "/dev/" + os.path.basename(tty)
    raise FlashError("boîtier 0483:5751 introuvable. Est-il branché ?")


class Device:
    def __init__(self, port, timeout=5.0):
        self.timeout = timeout
        try:
            self.fd = os.open(port, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        except PermissionError:
            raise FlashError(f"accès refusé à {port} (voir la règle udev)")
        except OSError as e:
            raise FlashError(f"ouverture de {port} impossible : {e.strerror}")
        try:
            fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise FlashError(f"{port} est déjà utilisé par un autre programme")
        # Mode brut : sans cela, le noyau modifierait certains octets.
        a = termios.tcgetattr(self.fd)
        a[0] = a[1] = a[3] = 0
        a[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
        a[4] = a[5] = termios.B115200
        a[6][termios.VMIN] = a[6][termios.VTIME] = 0
        termios.tcsetattr(self.fd, termios.TCSANOW, a)
        termios.tcflush(self.fd, termios.TCIOFLUSH)

    def _send(self, cmd, addr=0, length=0, data=b""):
        pkt = bytes([0x55, cmd]) + addr.to_bytes(2, "little") + length.to_bytes(2, "little") + data
        self._send_raw(pkt)

    def _send_raw(self, pkt):
        pkt = pkt.ljust(64, b"\0")
        while pkt:
            if not select.select([], [self.fd], [], self.timeout)[1]:
                raise FlashError("le boîtier n'accepte plus de données")
            pkt = pkt[os.write(self.fd, pkt):]

    def _recv(self, n):
        out = bytearray()
        while len(out) < n:
            if not select.select([self.fd], [], [], self.timeout)[0]:
                raise FlashError(f"pas de réponse du boîtier ({len(out)}/{n} octets reçus)")
            block = os.read(self.fd, n - len(out))
            if not block:
                raise FlashError("boîtier déconnecté")
            out += block
        return bytes(out)

    def identify(self):
        self._send(0x81)
        r = self._recv(64)
        if r[0] != 0xAA or r[1:4] != b"NES":
            raise FlashError("réponse d'identification inattendue : " + r.hex(" "))
        name = bytearray()
        for c in r[1:]:
            if c == 0 or c > 0x7F:
                break
            name.append(c)
        return name.decode("ascii")

    def reset(self):
        self._send(0x80)
        self._recv(4)

    def write(self, addr, *values):
        for v in values:
            self._send(0x02, addr, 1, bytes([v & 0xFF]))
            self._recv(4)

    def set_unlock(self, *addrs):
        pkt = bytearray(64)
        pkt[0:2] = b"\x55\x03"
        for i, a in enumerate(addrs):
            pkt[12 + 4 * i:14 + 4 * i] = a.to_bytes(2, "little")
        self._send_raw(bytes(pkt))
        self._recv(4)

    def _write_block(self, cmd, addr, data):
        for i in range(0, len(data), CHUNK):
            part = data[i:i + CHUNK]
            self._send(cmd, addr + i, len(part), part)
            self._recv(4)

    def write_block(self, addr, data):
        self._write_block(0x02, addr, data)

    def program(self, addr, data):
        self._write_block(0x04, addr, data)

    def read(self, addr, length):
        out = b""
        while len(out) < length:
            n = min(0x2000, length - len(out))
            self._send(0x00, addr + len(out), n)
            out += self._recv(n)
        return out


def progress(label, done, total):
    if sys.stdout.isatty() or done == total:
        end = "\n" if done == total else ""
        print(f"\r{label} : {100 * done // total:3d} %", end=end, flush=True)


def select_boot_bank(dev):
    dev.reset()
    for reg, val in ((0x5000, 0xFF), (0x5100, 0xE0), (0x5200, 0x1F), (0x5400, 0x1F), (0x5600, 4)):
        dev.write(reg, val)


def banks(dev, size):
    """Sélectionne tour à tour chaque banque de 32 Kio."""
    dev.write(0x5200, 0x1F)
    dev.write(0x5600, 7)
    for off in range(0, size, BANK):
        if off & 0x7FFFF == 0:
            dev.write(0x5000, off >> 22)
            dev.write(0x5100, off >> 14)
        dev.write(0x8001, off >> 15)
        yield off, min(BANK, size - off)


def read_rom(dev, size, label):
    out = b""
    for off, n in banks(dev, size):
        out += dev.read(0x8000, n)
        progress(label, off + n, size)
    return out


def cart_info(dev):
    select_boot_bank(dev)
    h = dev.read(0xF000, 64)
    if h[:3] != b"852":
        return None
    return {
        "title": h[3:31].split(b"\0")[0].decode("ascii", "replace"),
        "prg": (h[0x25] + 1) * 0x4000,
        "chr": h[0x22] * 0x2000,
        "mapper": h[0x28],
        "battery": h[0x29] & 1,
        # Le flasheur inverse ce bit à l'écriture ; on le remet à l'endroit.
        "vertical": 0 if h[0x29] & 8 else 1,
    }


def parse_rom(path):
    raw = open(path, "rb").read()
    if raw[:4] != b"NES\x1a":
        raise FlashError("ce fichier n'est pas une ROM iNES (.nes)")
    prg, chr_, f6, f7 = raw[4], raw[5], raw[6], raw[7]
    if f7 & 0x0C == 0x08 and (raw[8] or raw[9]):
        raise FlashError("en-tête NES 2.0 étendu non pris en charge")
    mapper = (f7 & 0xF0) | (f6 >> 4)
    if mapper not in MAPPERS:
        ok = ", ".join(f"{k} ({v})" for k, v in MAPPERS.items())
        raise FlashError(f"mapper {mapper} non pris en charge. Acceptés : {ok}")
    if f6 & 4:
        raise FlashError("ROM avec « trainer » non prise en charge")
    if f6 & 8:
        raise FlashError("ROM à 4 écrans (four-screen) non prise en charge")
    size = prg * 0x4000 + chr_ * 0x2000
    if prg == 0 or size > MAX_ROM:
        raise FlashError(f"taille de ROM non prise en charge : {size // 1024} Kio")
    if len(raw) - 16 < size:
        raise FlashError("fichier ROM tronqué")
    return raw[16:16 + size], prg, chr_, mapper, f6


def load_boot(path):
    """Accepte boot.bin (4 Kio) ou le .exe d'origine."""
    try:
        with open(path, "rb") as f:
            if os.path.getsize(path) != BOOT_SIZE:
                f.seek(BOOT_OFFSET)
            boot = f.read(BOOT_SIZE)
    except FileNotFoundError:
        raise FlashError(f"{path} introuvable. Placez boot.bin à côté de nesflash.py, ou "
                         "recréez-le : python3 nesflash.py extract-boot nes_flash_20250304.exe")
    if len(boot) != BOOT_SIZE or zlib.crc32(boot) != BOOT_CRC:
        raise FlashError(f"{path} est abîmé ou n'est pas la version attendue")
    return boot


def make_boot(template, path, prg, chr_, mapper, f6):
    """Bloc de 4 Kio lu par la cartouche au démarrage : infos du jeu + chargeur."""
    b = bytearray(template)
    name = os.path.splitext(os.path.basename(path))[0].encode("ascii", "replace")[:27]
    b[0:3] = b"852"
    b[3:31] = name.ljust(28, b"\0")
    b[0x1F:0x21] = b"\0\0"
    b[0x21], b[0x22] = prg, chr_
    b[0x23:0x25] = b"\0\0"
    b[0x25], b[0x26], b[0x27] = prg - 1, max(chr_ - 1, 0), 0
    b[0x28] = mapper
    b[0x29] = 0x80 | ((2 + (~f6 & 1)) << 3) | ((f6 >> 1) & 1)
    return bytes(b)


def erase(dev, limit=300):
    dev.reset()
    dev.write(0x8000, 0xF0)
    for addr, val in ((0x8AAA, 0xAA), (0x8555, 0x55), (0x8AAA, 0x80),
                      (0x8AAA, 0xAA), (0x8555, 0x55), (0x8AAA, 0x10)):
        dev.write(addr, val)
    start = time.monotonic()
    while True:
        time.sleep(1)
        if dev.read(0x8000, 4) == b"\xff" * 4:
            break
        t = int(time.monotonic() - start)
        if t > limit:
            raise FlashError("effacement trop long : cartouche mal insérée ou non réinscriptible ?")
        if sys.stdout.isatty():
            print(f"\rEffacement : {t} s", end="", flush=True)
    print("\rEffacement : terminé")


def write_rom(dev, data, boot):
    erase(dev)
    dev.set_unlock(0x8000, 0x8AAA, 0x8555, 0x8AAA)
    for off, n in banks(dev, len(data)):
        dev.program(0x8000, data[off:off + n])
        progress("Écriture", off + n, len(data))
    dev.reset()
    for reg, val in ((0x5000, 0xFF), (0x5100, 0xFE), (0x5600, 7), (0x5200, 1), (0x8000, 0)):
        dev.write(reg, val)
    dev.program(0xF000, boot)


def check(label, want, got):
    if want == got:
        return
    bad = [i for i, (a, b) in enumerate(zip(want, got)) if a != b]
    raise FlashError(f"vérification échouée ({label}) : {len(bad)} octets différents, "
                     f"le premier à 0x{bad[0]:X}. Nettoyez les contacts et recommencez.")


def cmd_info(dev, args):
    i = cart_info(dev)
    if not i:
        raise FlashError("cartouche vide, absente, ou non créée avec ce flasheur")
    print(f"Titre    : {i['title']}")
    print(f"Mapper   : {i['mapper']} ({MAPPERS.get(i['mapper'], '?')})")
    print(f"PRG/CHR  : {i['prg'] // 1024} / {i['chr'] // 1024} Kio")
    print(f"Pile     : {'oui' if i['battery'] else 'non'}")
    print(f"Miroir   : {'vertical' if i['vertical'] else 'horizontal'}")
    return i


def save_file(path, data, force):
    try:
        with open(path, "wb" if force else "xb") as f:
            f.write(data)
    except FileExistsError:
        raise FlashError(f"{path} existe déjà (ajoutez --force pour le remplacer)")
    print(f"{path} : {len(data)} octets, CRC32 {zlib.crc32(data):08X}")


def refuse_existing(args):
    if os.path.exists(args.file) and not args.force:
        raise FlashError(f"{args.file} existe déjà (ajoutez --force pour le remplacer)")


def cmd_dump(dev, args):
    refuse_existing(args)
    i = cmd_info(dev, args)
    data = read_rom(dev, i["prg"] + i["chr"], "Lecture")
    m = i["mapper"]
    head = bytes([0x4E, 0x45, 0x53, 0x1A, i["prg"] // 0x4000, i["chr"] // 0x2000,
                  (m & 15) << 4 | i["battery"] << 1 | i["vertical"], m & 0xF0]) + bytes(8)
    save_file(args.file, head + data, args.force)


def cmd_flash(dev, args):
    data, prg, chr_, mapper, f6 = args.rom
    boot = make_boot(args.boot, args.file, prg, chr_, mapper, f6)
    print(f"ROM : {os.path.basename(args.file)}, mapper {mapper} ({MAPPERS[mapper]}), "
          f"PRG {prg * 16} Kio, CHR {chr_ * 8} Kio")
    if not args.yes:
        if input("La cartouche va être ENTIÈREMENT effacée. Continuer ? [o/N] ").strip().lower() \
                not in ("o", "oui", "y", "yes"):
            raise FlashError("annulé, rien n'a été modifié")
    write_rom(dev, data, boot)
    select_boot_bank(dev)
    check("bloc de démarrage", boot, dev.read(0xF000, BOOT_SIZE))
    check("ROM", data, read_rom(dev, len(data), "Vérification"))
    print("Terminé : la cartouche est identique au fichier.")


def open_save_ram(dev):
    dev.reset()
    dev.write(0x5700, 1)
    dev.write(0x5500, 0)


def cmd_read_save(dev, args):
    refuse_existing(args)
    open_save_ram(dev)
    save_file(args.file, dev.read(0x6000, SAVE_SIZE), args.force)


def cmd_write_save(dev, args):
    open_save_ram(dev)
    dev.write_block(0x6000, args.save)
    check("sauvegarde", args.save, dev.read(0x6000, SAVE_SIZE))
    print("Sauvegarde écrite et vérifiée.")


def main():
    p = argparse.ArgumentParser(description="Flashkit NES (KY Technology) sous Linux")
    p.add_argument("--port", help="par défaut : détection automatique")
    s = p.add_subparsers(dest="cmd", required=True)
    s.add_parser("detect", help="tester la communication, sans toucher à la cartouche")
    s.add_parser("info", help="afficher les infos de la cartouche")
    for n, h in (("dump", "copier la cartouche vers un .nes"),
                 ("read-save", "copier la sauvegarde vers un .sav")):
        c = s.add_parser(n, help=h)
        c.add_argument("file")
        c.add_argument("--force", action="store_true", help="remplacer le fichier existant")
    c = s.add_parser("flash", help="effacer puis écrire un .nes sur la cartouche")
    c.add_argument("file")
    c.add_argument("--boot", "--exe", default=BOOT_FILE,
                   help="boot.bin ou .exe d'origine (par défaut : boot.bin à côté du script)")
    c.add_argument("-y", "--yes", action="store_true", help="ne pas demander confirmation")
    c = s.add_parser("write-save", help="écrire un .sav sur la cartouche")
    c.add_argument("file")
    c = s.add_parser("extract-boot", help="recréer boot.bin à partir du .exe d'origine")
    c.add_argument("exe")
    args = p.parse_args()
    try:
        if args.cmd == "extract-boot":
            boot = load_boot(args.exe)
            with open(BOOT_FILE, "wb") as f:
                f.write(boot)
            print(f"Créé : {BOOT_FILE}")
            return
        # Tout ce qui peut échouer côté fichiers est vérifié avant de toucher au boîtier.
        if args.cmd == "flash":
            args.rom, args.boot = parse_rom(args.file), load_boot(args.boot)
        if args.cmd == "write-save":
            args.save = open(args.file, "rb").read()
            if len(args.save) != SAVE_SIZE:
                raise FlashError("une sauvegarde doit faire exactement 8192 octets")
        port = args.port or find_port()
        dev = Device(port)
        print(f"Boîtier : {dev.identify()} sur {port}")
        if args.cmd != "detect":
            {"info": cmd_info, "dump": cmd_dump, "flash": cmd_flash,
             "read-save": cmd_read_save, "write-save": cmd_write_save}[args.cmd](dev, args)
    except (FlashError, OSError) as e:
        sys.exit(f"Erreur : {e}")
    except KeyboardInterrupt:
        sys.exit("\nInterrompu. Si un flash était en cours, relancez-le.")


if __name__ == "__main__":
    main()
