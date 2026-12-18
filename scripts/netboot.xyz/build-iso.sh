#!/usr/bin/env bash
#
# Build a Debian netinst ISO that installs one host from menu/trixie.ipxe
# without netboot.xyz: same preseed, same post-install scripts, same result.
#
#   scripts/netboot.xyz/build-iso.sh server-02        # host name ...
#   scripts/netboot.xyz/build-iso.sh s02              # ... or node name
#   scripts/netboot.xyz/build-iso.sh -o ~/iso s02     # other output dir
#
# Downloads the latest netinst ISO of the menu's deb_release (checked against
# SHA512SUMS, kept for the next run), adds assets/preseed/, assets/scripts/ and
# bootstrap-salt.sh, and puts a boot entry with the host's kernel command line
# first in the UEFI menu. Writes <dir>/<host>-<iso name>, default dir
# scripts/netboot.xyz/iso/ (gitignored). The ISO holds the host's LUKS
# passphrase: treat it like menu/trixie.ipxe. See README.md, "Installing
# from an ISO".
#
# Needs curl and xorriso (brew install xorriso / apt install xorriso).
set -euo pipefail

usage() {
  sed -n '3,18p' "$0" | sed 's/^# \{0,1\}//'
  exit "${1:-0}"
}

die() { echo "build-iso: $*" >&2; exit 1; }

here=$(cd "$(dirname "$0")" && pwd)
menu="$here/menu/trixie.ipxe"
assets="$here/assets"
bootstrap="$here/../../3pfs/salt-bootstrap/bootstrap-salt.sh"
outdir="$here/iso"

while getopts 'o:h' opt; do
  case $opt in
    o) outdir=$OPTARG ;;
    h) usage ;;
    *) usage 64 ;;
  esac
done
shift $((OPTIND - 1))
[ $# -eq 1 ] || usage 64
host=$1

for tool in curl xorriso awk sed; do
  command -v "$tool" >/dev/null || die "$tool not found (xorriso: brew install xorriso)"
done
if command -v sha512sum >/dev/null; then sha512() { sha512sum "$1" | cut -d' ' -f1; }
else                                     sha512() { shasum -a 512 "$1" | cut -d' ' -f1; }; fi
if command -v md5sum >/dev/null; then    md5() { md5sum "$1" | cut -d' ' -f1; }
else                                     md5() { command md5 -q "$1"; }; fi

[ -r "$menu" ] || die "$menu not found"
[ -r "$bootstrap" ] || die "$bootstrap not found (git submodule update --init 3pfs/salt-bootstrap)"

# --- values from the iPXE menu ----------------------------------------------
# `set <name> <value>`; prints nothing for a name that is set to nothing.
menu_has() { awk -v k="$1" '$1 == "set" && $2 == k { f = 1 } END { exit !f }' "$menu"; }
menu_get() {
  menu_has "$1" || die "$menu has no 'set $1'"
  awk -v k="$1" '$1 == "set" && $2 == k { $1 = $2 = ""; sub(/^ +/, ""); print; exit }' "$menu"
}
# A value that goes onto the kernel command line: no spaces, no quotes, no
# iPXE variables (they are not expanded here).
plain() {
  local name=$1 value
  value=$(menu_get "$name")
  [ -n "$value" ] || die "$name is empty in $menu"
  case $value in
    *[[:space:]\"]*) die "$name in $menu contains a space or a double quote, which the kernel command line can't carry" ;;
    *\$\{*) die "$name in $menu refers to another variable, which this script doesn't expand" ;;
  esac
  printf '%s' "$value"
}

node=$(awk -v h="$host" '$1 == "set" && $2 ~ /^di_hostname_/ && $3 == h { sub(/^di_hostname_/, "", $2); print $2; exit }' "$menu")
if [ -z "$node" ] && menu_has "di_hostname_$host"; then node=$host; fi
if [ -z "$node" ]; then
  known=$(awk '$1 == "set" && $2 ~ /^di_hostname_/ && $3 != "" { printf " %s", $3 }' "$menu")
  die "no host '$host' in $menu. Hosts:$known"
fi

hostname=$(plain "di_hostname_$node")
dev=$(plain "net_dev_$node")
ip=$(plain "net_ip_$node")
disk=$(menu_get "di_disk_$node")
[ -n "$disk" ] || die "di_disk_$node is empty in $menu. Set it to the /dev/disk/by-id/ name of $hostname's disk (ls -l /dev/disk/by-id/ | grep -v -- -part on the host)"
disk=$(plain "di_disk_$node")
crypto=$(plain "crypto_root_passwd_$node")

release=$(plain deb_release)
arch=$(plain deb_arch)
vga=$(plain di_vga)
locale=$(plain di_locale)
domain=$(plain di_domain)
auto=$(plain di_auto)
mask=$(plain net_mask)
gw=$(plain net_gw)
ns1=$(plain net_ns_1)
ns2=$(plain net_ns_2)

case $release in
  trixie) major=13 ;;
  *) die "deb_release $release: add its version number to build-iso.sh" ;;
esac
[ "$arch" = amd64 ] || die "deb_arch $arch: only amd64 is supported (the ISO paths are install.amd)"

# --- latest netinst ISO -------------------------------------------------------
cdimage="https://cdimage.debian.org/debian-cd/current/$arch/iso-cd"
mkdir -p "$outdir"
work=$(mktemp -d "${TMPDIR:-/tmp}/build-iso.XXXXXX")
trap 'rm -rf "$work"' EXIT

curl -fsSL "$cdimage/SHA512SUMS" -o "$work/SHA512SUMS" || die "can't fetch $cdimage/SHA512SUMS"
read -r iso_sum iso_name < <(awk -v re="^debian-$major\\.[0-9.]+-$arch-netinst\\.iso\$" '$2 ~ re { print $1, $2; exit }' "$work/SHA512SUMS") \
  || die "no debian-$major netinst ISO in $cdimage. Is $release still the current stable release? Older ones are under https://cdimage.debian.org/cdimage/archive/"
iso="$outdir/$iso_name"

if [ -f "$iso" ] && [ "$(sha512 "$iso")" = "$iso_sum" ]; then
  echo "Using $iso"
else
  echo "Downloading $cdimage/$iso_name"
  curl -fL --progress-bar -C - "$cdimage/$iso_name" -o "$iso" \
    || die "download of $iso_name failed. Run again to resume, or delete $iso to start over."
  [ "$(sha512 "$iso")" = "$iso_sum" ] || { rm -f "$iso"; die "$iso_name does not match SHA512SUMS, deleted it. Run again."; }
fi

# --- files added to the ISO -------------------------------------------------
# /preseed: assets/preseed as deploy.sh ships it, plus iso.cfg.
# /scripts: assets/scripts plus bootstrap-salt.sh, as deploy.sh ships them.
mkdir -p "$work/preseed" "$work/scripts"
cp "$assets"/preseed/* "$work/preseed/"
cp "$assets"/scripts/* "$bootstrap" "$work/scripts/"

# late_command fetches the scripts from http_server. Take them from the ISO
# instead, which is still mounted at /cdrom when late_command runs.
# ${http_server} is the preseed's own variable: match it literally.
adv="$work/preseed/advanced.cfg"
fetch="in-target wget http://\${http_server}/scripts/"
wgets=$(grep -cF "$fetch" "$adv" || true)
sed "s#$fetch"'\([A-Za-z0-9._-]*\) -O /root/\.config/\1;#cp /cdrom/scripts/\1 /target/root/.config/\1;#' \
  "$adv" > "$adv.new"
mv "$adv.new" "$adv"
cps=$(grep -c 'cp /cdrom/scripts/' "$adv" || true)
if [ "$wgets" -eq 0 ] || [ "$cps" -ne "$wgets" ] || grep -Eq 'http_server|wget' "$adv"; then
  die "can't rewrite late_command in assets/preseed/advanced.cfg for the ISO: expected lines like
  in-target wget http://\${http_server}/scripts/<name> -O /root/.config/<name>; \\"
fi
while read -r s; do
  [ -f "$work/scripts/$s" ] || die "late_command runs $s, which is not in assets/scripts/"
done < <(sed -n 's#.*cp /cdrom/scripts/\([^ ]*\) .*#\1#p' "$adv")

# The network install gets an address by DHCP and adds the static one in
# early_command, which only works once the network is up. From the ISO the
# preseed loads before netcfg, so netcfg sets the static address itself.
# Nameservers go here, not on the kernel line: netcfg wants them separated
# by spaces.
cat > "$work/preseed/iso.cfg" <<EOF
## Generated by build-iso.sh for $hostname. The ISO boots with
## preseed/file=/cdrom/preseed/iso.cfg; this file holds what differs from
## the network install, then loads the usual chain from preseed.cfg.

## static address in the installer, instead of DHCP
d-i netcfg/disable_autoconfig boolean true
d-i netcfg/get_ipaddress string $ip
d-i netcfg/get_netmask string $mask
d-i netcfg/get_gateway string $gw
d-i netcfg/get_nameservers string $ns1 $ns2
d-i netcfg/confirm_static boolean true

## preseed chain-load next hop
d-i preseed/include string preseed.cfg
EOF

chmod 755 "$work/preseed" "$work/scripts"
chmod 644 "$work/preseed"/* "$work/scripts"/*
chmod 755 "$work/preseed"/*.sh "$work/scripts"/*.sh

# --- boot menu --------------------------------------------------------------
# UEFI boots GRUB with /boot/grub/grub.cfg. The new entry goes first, so it
# is the default, but GRUB waits for Enter: an ISO left in the drive must not
# reinstall the host after the reboot. BIOS boot (isolinux) is left as it
# is; this install needs UEFI.
xorriso -osirrox on -indev "$iso" \
  -extract /boot/grub/grub.cfg "$work/grub.cfg" \
  -extract /md5sum.txt "$work/md5sum.txt" 2>"$work/xorriso.log" \
  || { cat "$work/xorriso.log" >&2; die "can't read $iso"; }
chmod u+w "$work/grub.cfg" "$work/md5sum.txt"
for f in /install.amd/vmlinuz /install.amd/initrd.gz; do
  xorriso -indev "$iso" -find "$f" 2>/dev/null | grep -q . || die "$iso has no $f"
done
grep -q '^menuentry' "$work/grub.cfg" || die "no menuentry in the ISO's grub.cfg"
grep -q '^ *set timeout' "$work/grub.cfg" && die "the ISO's grub.cfg sets a timeout; check that the new entry can't start by itself"

# Kernel command line as in :deb13_install of the menu, but preseed/file
# instead of preseed/url, and no http_server (everything is on the ISO).
params=(
  priority=critical vga="$vga" locale="$locale" hostname="$hostname" domain="$domain"
  auto-install/enable="$auto" netcfg/choose_interface="$dev"
  partman-auto/disk="/dev/disk/by-id/$disk" preseed/file=/cdrom/preseed/iso.cfg
  crypto_root_passwd="$crypto" net_dev_1="$dev" net_ns_1="$ns1" net_ns_2="$ns2"
  net_ip_1="$ip" net_gw_1="$gw" net_mask_1="$mask"
)
# GRUB parses the line like a shell: single-quote every word.
grub_args=""
for p in "${params[@]}"; do
  grub_args+=" '${p//\'/\'\\\'\'}'"
done

# Through the environment: awk -v would expand backslashes, and argv shows
# up in ps.
# The theme shows about 40 characters; `e` on the entry shows the disk id.
# No --hotkey: Debian's entries use g, i, a, d and s (speech synthesis), and
# a key that starts this entry by accident erases the disk.
title="Install $hostname - ERASES its disk" args=$grub_args awk '
  !done && /^menuentry/ {
    print "menuentry \x27" ENVIRON["title"] "\x27 {"
    print "    set background_color=black"
    print "    linux    /install.amd/vmlinuz" ENVIRON["args"] " ---"
    print "    initrd   /install.amd/initrd.gz"
    print "}"
    done = 1
  }
  { print }
' "$work/grub.cfg" > "$work/grub.cfg.new"
mv "$work/grub.cfg.new" "$work/grub.cfg"

# --- checksums the installer can verify -------------------------------------
{
  awk '$2 != "./boot/grub/grub.cfg" && $2 !~ /^\.\/(preseed|scripts)\// { print }' "$work/md5sum.txt"
  echo "$(md5 "$work/grub.cfg")  ./boot/grub/grub.cfg"
  for f in "$work"/preseed/* "$work"/scripts/*; do
    echo "$(md5 "$f")  ./${f#"$work"/}"
  done
} > "$work/md5sum.txt.new"
mv "$work/md5sum.txt.new" "$work/md5sum.txt"

# --- write the ISO ----------------------------------------------------------
out="$outdir/$hostname-$iso_name"
rm -f "$out.tmp"
if ! (umask 077 && xorriso -indev "$iso" -outdev "$out.tmp" \
        -map "$work/preseed" /preseed \
        -map "$work/scripts" /scripts \
        -map "$work/grub.cfg" /boot/grub/grub.cfg \
        -map "$work/md5sum.txt" /md5sum.txt \
        -boot_image any replay) 2>"$work/xorriso.log"; then
  cat "$work/xorriso.log" >&2
  rm -f "$out.tmp"
  die "xorriso failed"
fi
mv "$out.tmp" "$out"

cat <<EOF

Wrote $out
  host       $hostname.$domain, $dev, $ip
  disk       /dev/disk/by-id/$disk (erased)
  boot       UEFI only; pick "Install $hostname - ERASES its disk", press Enter

The ISO contains $hostname's LUKS passphrase. Delete it, and wipe the stick,
when the install is done.
EOF
