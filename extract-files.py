#!/usr/bin/env -S PYTHONPATH=../../../tools/extract-utils python3
#
# SPDX-FileCopyrightText: 2024 The LineageOS Project
# SPDX-License-Identifier: Apache-2.0
#

import struct

import extract_utils.tools

extract_utils.tools.DEFAULT_PATCHELF_VERSION = '0_9'

from extract_utils.fixups_blob import (
    blob_fixup,
    blob_fixups_user_type,
)
from extract_utils.fixups_lib import (
    lib_fixup_remove,
    lib_fixups,
    lib_fixups_user_type,
)
from extract_utils.main import (
    ExtractUtils,
    ExtractUtilsModule,
)

namespace_imports = [
    'hardware/qcom-caf/common/libqti-perfd-client',
    'hardware/qcom-caf/sdm845',
    'hardware/qcom-caf/wlan',
    'hardware/xiaomi',
    'vendor/qcom/opensource/commonsys-intf/display',
    'vendor/qcom/opensource/commonsys/display',
    'vendor/qcom/opensource/dataservices',
    'vendor/qcom/opensource/display',
]

def lib_fixup_vendor_suffix(lib: str, partition: str, *args, **kwargs):
    return f'{lib}_{partition}' if partition == 'vendor' else None


lib_fixups: lib_fixups_user_type = {
    **lib_fixups,
    (
        'com.qualcomm.qti.dpm.api@1.0',
        'com.qualcomm.qti.imscmservice@1.0',
        'com.qualcomm.qti.imscmservice@2.0',
        'com.qualcomm.qti.imscmservice@2.1',
        'com.qualcomm.qti.imscmservice@2.2',
        'com.qualcomm.qti.uceservice@2.0',
        'com.qualcomm.qti.uceservice@2.1',
        'libmmosal',
        'vendor.qti.hardware.radio.ims@1.0',
        'vendor.qti.hardware.radio.ims@1.1',
        'vendor.qti.hardware.radio.ims@1.2',
        'vendor.qti.hardware.radio.ims@1.3',
        'vendor.qti.hardware.radio.ims@1.4',
        'vendor.qti.hardware.wifidisplaysession@1.0',
        'vendor.qti.ims.callinfo@1.0',
        'vendor.qti.ims.rcsconfig@1.0',
        'vendor.qti.imsrtpservice@2.0',
        'vendor.qti.imsrtpservice@2.1',
    ): lib_fixup_vendor_suffix,
    (
        'libwifi-hal-ctrl',
    ): lib_fixup_remove,
}

def pp13_add_mode(data, src, regs, width, height, record):
    # ParameterParser V1.3.1: u32 section table offset and count at 0x98, each
    # section {u64 index, offset, size}: descriptors, data, trailer. A descriptor
    # is {u64 id, name[32], u64, u64, u64 data offset, u64 size}, node ids are
    # 1..N. A sensor mode is a 30 qword record in resolutionData plus its own
    # node subtree, which the record and the regSetting entries refer to by id.
    # Append a copy of mode src with new node ids, then edit it.
    table, count = struct.unpack_from('<2I', data, 0x98)
    sections = [list(struct.unpack_from('<3Q', data, table + 24 * k)) for k in range(count)]
    (_, d_off, d_size), (_, base, b_size), (_, t_off, t_size) = sections
    desc = {}
    for o in range(d_off, d_off + d_size, 72):
        desc[struct.unpack_from('<Q', data, o)[0]] = o

    def name(i):
        return data[desc[i] + 8 : desc[i] + 40].split(b'\0')[0]

    def blob(i):
        off, size = struct.unpack_from('<2Q', data, desc[i] + 56)
        return bytes(data[base + off : base + off + size])

    def qwords(b):
        return list(struct.unpack('<%dQ' % (len(b) // 8), b))

    (info,) = [i for i in desc if name(i) == b'resolutionInfo']
    (res,) = [i for i in desc if name(i) == b'resolutionData']
    records = qwords(blob(res))
    rec = records[30 * src : 30 * src + 30]
    first, last = rec[2], rec[29]  # streamConfiguration .. capability
    remap = {i: max(desc) + 1 + i - first for i in range(first, last + 1)}
    values = {}
    extra, new_desc = bytearray(), bytearray()

    for i in range(first, last + 1):
        b = blob(i)
        if name(i) == b'regSetting':
            q = qwords(b)
            for k in range(0, len(q), 10):
                # {?, slaveAddr id, address, ?, registerData id, ..., delayUs id}
                q[k + 1], q[k + 4], q[k + 9] = remap[q[k + 1]], remap[q[k + 4]], remap[q[k + 9]]
                if q[k + 2] in regs:
                    values[q[k + 4]] = regs[q[k + 2]]
            b = struct.pack('<%dQ' % len(q), *q)
        elif name(i) == b'streamConfiguration':
            q = qwords(b)
            q[4], q[5] = width, height
            b = struct.pack('<%dQ' % len(q), *q)
        elif remap[i] in values:
            b = struct.pack('<Q', values[remap[i]])
        d = bytearray(data[desc[i] : desc[i] + 72])
        struct.pack_into('<Q', d, 0, remap[i])
        struct.pack_into('<2Q', d, 56, b_size + len(extra), len(b))
        new_desc += d
        extra += b
    for k in (2, 13, 17, 19, 25, 27, 29):
        rec[k] = remap[rec[k]]
    for k, v in record.items():
        rec[k] = struct.unpack('<Q', struct.pack('<d', v))[0] if isinstance(v, float) else v
    res_blob = struct.pack('<%dQ' % (len(records) + 30), *(records + rec))
    struct.pack_into('<2Q', data, desc[res] + 56, b_size + len(extra), len(res_blob))
    extra += res_blob
    info_off = struct.unpack_from('<Q', data, desc[info] + 56)[0]
    struct.pack_into('<Q', data, base + info_off + 8, len(records) // 30 + 1)

    out = bytearray(data[:d_off + d_size]) + new_desc
    new_base = len(out)
    out += data[base : base + b_size] + extra
    new_trailer = len(out)
    out += data[t_off : t_off + t_size]
    for k, s in enumerate(((0, d_off, d_size + len(new_desc)), (1, new_base, b_size + len(extra)), (2, new_trailer, t_size))):
        struct.pack_into('<3Q', out, table + 24 * k, *s)
    struct.pack_into('<I', out, 0x1C, len(out))
    return out


def blob_fixup_imx486_60fps(ctx, file, file_path, *args, **kwargs):
    # The only sensor mode is 4032x3016@30. Add a non-binned 3840x2160@60 crop
    # from the sensor center: 47% faster VT clock (VCO 1200 -> 1764 MHz), output
    # PLL and CSI link from 5088 to 6000 Mbps, and an output pixel clock the IFE
    # keeps up with.
    width, height, frame_length = 3840, 2160, 2337
    x0, y0 = (4032 - width) // 2, (3016 - height) // 2
    regs = {}
    for addr, value in {
        0x0202: frame_length - 10, 0x0306: 147, 0x0340: frame_length, 0x0344: x0, 0x0346: y0,
        0x0348: x0 + width - 1, 0x034A: y0 + height - 1, 0x034C: width, 0x034E: height, 0x0820: 6000,
    }.items():
        regs[addr], regs[addr + 1] = value >> 8, value & 0xFF
    regs[0x030F] = 0x7D
    with open(file_path, 'rb') as f:
        data = bytearray(f.read())
    data = pp13_add_mode(data, 0, regs, width, height,
                         {4: frame_length, 6: frame_length - height - 1, 7: 780000000, 10: 60.0})
    with open(file_path, 'wb') as f:
        f.write(data)


blob_fixups: blob_fixups_user_type = {
    'system_ext/bin/wfdservice': blob_fixup()
        .add_needed('libwfdservice_shim.so'),
    'system_ext/etc/permissions/qcrilhook.xml': blob_fixup()
        .regex_replace('/product/framework/', '/system_ext/framework/'),
    'system_ext/etc/permissions/qti_libpermissions.xml': blob_fixup()
        .regex_replace('name="android.hidl.manager-V1.0-java', 'name="android.hidl.manager@1.0-java'),
    'system_ext/lib/libwfdmmsrc_system.so': blob_fixup()
        .add_needed('libgui_shim.so'),
    'system_ext/lib/libwfdservice.so': blob_fixup()
        .replace_needed('android.media.audio.common.types-V2-cpp.so', 'android.media.audio.common.types-V4-cpp.so'),
    'system_ext/lib64/lib-imsvideocodec.so': blob_fixup()
        .add_needed('libgui_shim.so'),
    'system_ext/lib64/libwfdnative.so': blob_fixup()
        .add_needed('libbinder_shim.so')
        .add_needed('libinput_shim.so'),
    'vendor/bin/pm-service': blob_fixup()
        .add_needed('libutils-v33.so'),
    'vendor/etc/camera/camxoverridesettings.txt': blob_fixup()
        .regex_replace(r'\Z', 'maxNonHfrFps=60\n'),
    ('vendor/lib/camera/com.qti.sensormodule.shark_imx486.bin', 'vendor/lib/camera/com.qti.sensormodule.shark_imx486vcm.bin'): blob_fixup()
        .call(blob_fixup_imx486_60fps, need_tmp_dir=False),
    'vendor/lib/camera/components/com.qti.node.watermark.so': blob_fixup()
        .add_needed('libpiex_shim.so'),
    'vendor/lib/hw/camera.qcom.so': blob_fixup()
        # IPENode::UpdateClock: budget the IPE clock for 60 fps, there are no session parameters
        .sig_replace('98 68 01 EE 10 0A BA F1 00 0F D0 46 B8 EE 41 1A 08 BF 4F F0 1E 08 21 EE 00 0A',
                     '98 68 01 EE 10 0A 4F F0 3C 08 C2 46 B8 EE 41 1A 00 BF 00 BF 00 BF 21 EE 00 0A')
        # and raise its frame cycle overhead factor from 1.2 to 1.8
        .sig_replace('A6 DC 2E 00 9A 99 99 3F 5C 8F 42 3F', 'A6 DC 2E 00 66 66 E6 3F 5C 8F 42 3F'),
    'vendor/lib/hw/com.qti.chi.override.so': blob_fixup()
        # ChxSensorModeSelect::IsMatchingWidth/Height: accept a mode 9/8 of the optimal size,
        # CameraX pairs 1080p video with a 1600x1200 preview
        .sig_replace('FF E7 0C 98 40 69 0B 99 09 68 00 22 88 42 28 BF 01 22 0D 92 17 E0 0C 98 40 69 0B 99 09 68',
                     '0C 98 40 69 00 EB D0 00 00 22 88 42 28 BF 01 22 0D 92 18 E0 00 BF 0C 98 40 69 00 EB D0 00')
        .sig_replace('FF E7 0C 98 80 69 0B 99 49 68 00 22 88 42 28 BF 01 22 0D 92 17 E0 0C 98 80 69 0B 99 49 68',
                     '0C 98 80 69 00 EB D0 00 00 22 88 42 28 BF 01 22 0D 92 18 E0 00 BF 0C 98 80 69 00 EB D0 00')
        # IsMatchingFrameRate: modes at least as fast as requested up to 2160 wide, 30 fps modes
        # only above (4K and photo stay on the full size mode)
        .sig_replace('80 B5 88 B0 0A 46 03 46 07 90 06 91 00 20 05 90 04 90 07 99 91 ED 0E 0A B8 EE 40 0A 8D ED 05 0A 06 99 D1 ED 06 0B B7 EE E0 0B 8D ED 04 0A 9D ED 05 0A 9D ED 04 1A 30 EE 41 0A 10 EE 10 1A 03 90 08 46 02 92 01 93 FF F7 C9 FF 41 EC 30 0B F6 EE 00 1B F4 EE E1 0B F1 EE 10 FA 03 98 48 BF 01 20 08 B0 80 BD',
                     '82 6B 0B 68 00 20 B3 F5 07 6F 03 D9 1E 2A 98 BF 01 20 70 47 D1 ED 06 0B BC EE 60 0B 10 EE 10 3A 9A 42 28 BF 01 20 70 47 00 BF 00 BF 00 BF 00 BF 00 BF 00 BF 00 BF 00 BF 00 BF 00 BF 00 BF 00 BF 00 BF 00 BF 00 BF 00 BF 00 BF 00 BF 00 BF 00 BF 00 BF 00 BF 00 BF 00 BF 00 BF 00 BF 00 BF 00 BF 00 BF 00 BF')
        # IsMatchingBestResolution: 3/4 of the optimal area is enough
        .sig_replace('11 98 41 69 80 69 48 43 0E 90 10 98 01 68 40 68 48 43 0D 90',
                     '42 69 80 69 50 43 0E 90 08 68 49 68 48 43 A0 EB 90 00 0D 90'),
    'vendor/lib64/libgoodixhwfingerprint.so': blob_fixup()
        .replace_needed('libvendor.goodix.hardware.fingerprintextension@1.0.so', 'vendor.goodix.hardware.fingerprintextension@1.0.so'),
    ('vendor/lib64/libwvhidl.so', 'vendor/lib64/mediadrm/libwvdrmengine.so'): blob_fixup()
        .add_needed('libcrypto_shim.so'),
    'vendor/lib/libvidhance.so': blob_fixup()
        .add_needed('libdemangle.so'),
    ('vendor/lib/libmmcamera_faceproc.so'): blob_fixup()
        .clear_symbol_version('__aeabi_memcpy')
        .clear_symbol_version('__aeabi_memset')
        .clear_symbol_version('__gnu_Unwind_Find_exidx'),
}  # fmt: skip

module = ExtractUtilsModule(
    'shark',
    'xiaomi',
    blob_fixups=blob_fixups,
    lib_fixups=lib_fixups,
    namespace_imports=namespace_imports,
)

if __name__ == '__main__':
    utils = ExtractUtils.device(module)
    utils.run()
