# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.

"""Prepare private coverage packages and attest the implementations loaded by pytest."""
import argparse
import compileall
import csv
from datetime import datetime, timezone
import hashlib
from importlib import import_module
from importlib.metadata import distribution
from importlib.util import module_from_spec, spec_from_file_location
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
from time import perf_counter_ns


ENGINE_SHA256 = {
    "stock": "2c72f745ed5c9e3acb0de5a7ee8e2b93fc0d898d4a462cf699690a33929920a2",
    "reuse": "86e8cad549a42309482601ddd49821732b9d52fba45efd008ac6aef28ff9aea4",
    "stock+bulk": "3132f24b6896cf27e298839a1b2930a25bef941b9e5e9c8255b9b8129e117d87",
    "reuse+bulk": "6fd5b343e3dd23dcc9d1804fb26e2d8e846cdaff9a3c3173bfe285f5a112d11f",
}
DATA_SHA256 = {
    "off": "6038af3f8b7b4c2d685715117564baff3d36e12ea6cccc3173d51f3964342a98",
    "on": "93dec6ea16d5ab5f4645855b2d00eaa1574bb1346521b40219ba650fac21e36c",
}
PYTEST_PATCHES = {
    "pytest_no_double_gc": ("_pytest/unraisableexception.py", "pytest-no-double-gc.patch", {
        "off": "e89f17e58cb4d1c9ec4c32dcadb4e3377166b9aafd7f8f0c5d19410a27987b32",
        "on": "746cbc0a58c5cb55197853f5e31490f3abdb453e652030bb9a882472d5e4284f",
    }),
    "pytest_parallel_rmrf": ("_pytest/pathlib.py", "pytest-parallel-rmrf.patch", {
        "off": "c9fe77dccbf52afa1196ff92870ed919e09f254c082710a86ed417fd3ca90329",
        "on": "0b9a01bed0d8495ff16a8b031eedb178bbe38144e7ce993e72c1b6e9c9891dd1",
    }),
    "pytest_fast_ctrl_exit": ("pytest/__main__.py", "pytest-fast-ctrl-exit.patch", {
        "off": "37f8b6a3df1aef71336bce85e366db968ede153dd72ad4e60bebff79e279dc40",
        "on": "b6dc52d024e9bd01f3db8318a37bd9cd651d30404b46ccc17bbe601b9c405756",
    }),
}
CORE_SHA256 = {
    "stock": "45d00c267f6f4e7e133701a0039e4cc8e3774928ee41b0ce5bf96315baf03549",
    "sysmon": "559ce15c2b95b6e9ad380240841a164d873e3295bf09f46b8afd6a3465ac3643",
}
SYSMON_SHA256 = {
    "stock": "4b96323ed6bd3995f544d5142b5e706d3969f514632ab70fa82f7c3189786773",
    "sysmon": "3181cef23764b9b66b4606cbafc55c0b0456f319f8e12d6c41d7647a274fafd8",
}
PLUGIN_SHA256 = {
    "stock": "7cc8a14b8cc8effa886c40fdfa058459d89686d62c53fea6721750e722a60f40",
    "parallel_parse": "ab5a610728ba57fe2bf6433495220205aaa11c506e0d2f333a7810d5b2e33f68",
    "no_dup_cov": "ca60ffee6f3aa2f499da7a54556ac2b10ff31edb0d35d516b898148c2ead94b5",
    "no_dup_cov+parallel_parse": "d5796694167f22214ec5897b44fe693778d7953acb6407c06e681340e6415530",
    "early_exit": "7363201c579df6d9224334a9dac88a75942977d27a2a8c58e40e119f76422e26",
    "early_exit+parallel_parse": "1c2d7088e9743e326d34239da34d1ec9f0d8eb99e465c38310cd506fbd4dacac",
    "early_exit+no_dup_cov": "50d551507d4b9cf2bcb1b52aacdc825bab0a1ed58963d77a6b8a599f7f3a59b9",
    "early_exit+no_dup_cov+parallel_parse": "e4f4e15a0b627226aaca83a00bc4cf32ef2311579e3070839b878218d84e931d",
}
REMOTE_SHA256 = {
    "stock": "86d2f8132b3ef7e190f622c2b3cfd83cde464a4dd07ccd75486b27b161336b3d",
    "pcore_worker": "0d78002776d6baac1b55519b5e6a6fbf6d9aaaa0567cc765077aa61b6b6497ea",
    "parallel_parse": "b8c98e9afb325d6a79613c87a1acab49c842465f08d89c638485505dc287c578",
    "parallel_parse+pcore_worker": "76d22e8772fd135c14f7072d76ea82a790a0229b4abf0f6383b5b4107b101896",
    "file_dispatch": "20fc4b2f9e8113d07758bdcc9c3061bacc76adf63d02e57aab191d04afbc462b",
    "file_dispatch+pcore_worker": "b221b26817dc51aafb65f5fd124bd3495b998d0e9120875a4febb9f6dd795c2b",
    "file_dispatch+parallel_parse": "5eeaae9ee808d3c0fec6346e2c749068165617f09aa7c4c38125c9cb68499098",
    "file_dispatch+parallel_parse+pcore_worker": "3288869ce6672cac63db1ab98d29c94fae145b8e11551d702df133d67b7be904",
    "fast_exit": "910170294170fae940b285ae82d3fbe3a24abf41c88617ddf7693f0767219cc3",
    "fast_exit+pcore_worker": "5c51dfd2a7fe3bb9fb2ccb4cdb187d65aaf407328f9cc53a45c056ceb57453d0",
    "fast_exit+parallel_parse": "79c56fadc49e1bc0c3f4b4c756fd3784cf5c978e32c033450ddd321d0aef55c2",
    "fast_exit+parallel_parse+pcore_worker": "601d12db37a8a3fafc6ceab5eb953dd9d40beb6960474867daf26c95c40f07d8",
    "fast_exit+file_dispatch": "6a1001bb83c4c980af92f49e8bd3a05a08c952ca306eedc7a67841f7d547f2d9",
    "fast_exit+file_dispatch+pcore_worker": "bd13e087e0f4343269fc218ac160bbe8aba299e66301ae4e9be6cd2638ea34cd",
    "fast_exit+file_dispatch+parallel_parse": "7270c4dcb70678a0116baffa93dff8f8ef0b8a92c5d7a0a9f0f337a97e7aa5e2",
    "fast_exit+file_dispatch+parallel_parse+pcore_worker": "2c98a1c9a1084e20d3ae232002549632ec91bcc998ba8f74e046d7321f7ccc5d",
}
SQLDATA_SHA256 = {
    "stock": "fd84fbd228966e363a0b0771c71c9630d8a8d47acebfa7dee781c3218882306e",
    "bitmap": "44f80a3a3bf8db35881f17dd71582a0a27a7050263d5f56586961988b070c768",
    "stock+keepopen": "b7de42b2c03e15258cf047839195ffde7e56f64e1f86ee20b17f89a8be83767e",
    "bitmap+keepopen": "84f3580e501918465a69c59dd9a531dc24d2544fb61400f4bab1b42c908f13c7",
    "stock+buffered": "86ce572a0aa20081fd0a479d79355e9ac317c1d6fbef9de7082904ccba2397f7",
    "stock+keepopen+buffered": "2e1cb826e693b0f644350927b4af27cc5c07181baf09fc35ff81a96f9ff15583",
    "bitmap+buffered": "823d1d69ba348d492f96c614a4ace67b5228e411c835d4ea3c54902589b82212",
    "bitmap+keepopen+buffered": "8b4b05cd355d95990612c9b43ac76ebe0f79c482172542ef43354c1dbdf2b22e",
}
COLLECTOR_SHA256 = {
    "stock": "7b13f8125ec97d5654ccba76f374baed272a9333a2258bf481f0c2e4227b24e1",
    "buffered": "e281f38fe54b5d31f3a943ee7eaf3c452cfde041fb90a88a2493bb3a1a9fe59d",
}
SQLITEDB_SHA256 = {
    "stock": "a923cc0fedcd49e4ec13ab2560d4e7734003f6d916fc421d1ec316f6ea214038",
    "keepopen": "81d803a46bf313f94115327f85c7add1d05d70de0cdb7f9ff955a281f055535d",
}
WORKERMANAGE_SHA256 = {
    "stock": "efbca7d514fb94bd16ef566862a435dc7a541cb1ffd1d3826fc0cf2026fca3de",
    "parallel_parse": "0c4ae5b21b8c6fe73ca061980eab21185fd9b7322ac8976dee83be470eb08760",
    "file_dispatch": "221339c6314abb7f03058842a03472b853f27ff5e274a8dd3c6c368e907d5756",
    "file_dispatch+parallel_parse": "dda35b4ecbf3b7723d048700db89e8cef600a76ce131835f10967df80970ef49",
    "parallel": "a7060165eb67677450ec1cadf5315f23dcf434054ec6bf6344e3c776a2a87711",
    "parallel+parallel_parse": "3e7592649e4bc6e7b9e3236c74790d84eb7b7e41aca6860f7a581f851c26b0ec",
    "parallel+file_dispatch": "27ffe19603bbb996bae3676cacf88ed45994ca45369274bb72c9980a7423df34",
    "parallel+file_dispatch+parallel_parse": "7d1715aa7243dc8c0652db3d7a71d9db66d9b1e2733d528c92607347e773a203",
    "early_exit": "a3bca52422d8794ad39c433b711f531226ad93d9cac8653c6e01c0c00a87bf6e",
    "early_exit+parallel_parse": "48a96c0e16272a6880592417b658c1be1ab3dd23bf31dd8aa89a36c781a3c8b9",
    "early_exit+file_dispatch": "009a10108a284892d8fa68240b716999b2f7ac5b9c31d85c0cb88b71affa9bc8",
    "early_exit+file_dispatch+parallel_parse": "d256e85a203e028fc581a8a78ccb7de49382edf37e4163a4b25dac20ddf5234b",
    "parallel+early_exit": "abd8e376f0895b6a7f9d6590e2651bbe7ebfe60fb388fe5dbf7eecd3b6b21712",
    "parallel+early_exit+parallel_parse": "432aeb407dc924fb7d0639bfa3737de52eb3e5089fdebab61fd1a96b95577827",
    "parallel+early_exit+file_dispatch": "ba1868a1bb15a300f7bf9be7cd2256412abad358e1d264ac7d83930e671999b6",
    "parallel+early_exit+file_dispatch+parallel_parse": "cffd82cc5aaeb78c69eb7943bac120289e314fc07ac86592d06626221ff5ab8b",
}
DSESSION_SHA256 = {
    "stock": "1b78c9e7efe0a1884048e075608fffac56c2c8c5a8e3f9e6a96d9f5137bb387e",
    "defer_teardown": "1ce6c0676976dc4d1342ac19e4267b53ba5b1aa041fd23e37ebd330a891f059a",
    "file_dispatch": "60c03b242e7559a420e822c3f0cc01d31bb67e960f5ca0988f29ecce5c0a53ef",
    "file_dispatch+defer_teardown": "c4e03bd655cc9dff974669f95384461ee117079013944e1ad2ecc5e2e364d81c",
    "no_dup_cov": "eecdea39f0861f6fe9489209e68f9523bd5e0819c0e760d313cf5358d24229ac",
    "no_dup_cov+defer_teardown": "b7ecbce98029718cf6c2f08fab7c740c35f5b9b1c834d843f3f6040b2a08697f",
    "no_dup_cov+file_dispatch": "feea975c9442dbf6f5d782ab442a6c4e58473afc48c21dd8c69d24585e29d17e",
    "no_dup_cov+file_dispatch+defer_teardown": "2f37c520a6379f8c31bdad715680aef532512ad2a21c7c10f62a81f199cfaec1",
    "early_exit": "3e4fd4fa48efdab55836d5445af82cb9acd7fca0a9e46f6cf851504b1f1d054f",
    "early_exit+file_dispatch": "f394fc746bed720a1c7a39af02644286730e64959d60033445f5134fd329ceca",
    "early_exit+no_dup_cov": "7d5539b2ec517f796bf7bc28bae24017fba66192899eb79d053276af1f163602",
    "early_exit+no_dup_cov+file_dispatch": "ddef7836145dfac95e47db7af2594db53ac1aaeed8e5a934a3cda23d4dd9daf1",
}
LOADSCOPE_SHA256 = {
    "stock": "1eb3b1031d74b120e0537593a7cfcedc9ca8142d41eda0eb22c3df6dc8dc0951",
    "fast_loadgroup": "2490988ce5c6e6d6ca8daf8360a931ad5bfebdeb2e4033c57e386c58cea1f16e",
}
FILE_DISPATCH_HELPER_SHA256 = "b55041301e2216272357dee9a6efc1a0903fda28b204d98f15f944a5d3efbf8b"
PARSER_SHA256 = {
    "stock": "3bd617cc1623419e98c702e1382f112c12e3f6161e7cfd25b2cc7af9ec046e48",
    "fast_parser": "96351bfcfa472bb3582b11beb1f2f1c5c1a3df072ddc0b569527f81a7049f393",
}
COV_PYTHON_SHA256 = {
    "stock": "9c173dd1c12c02ddd7547e55d785f2d19d41ab66c66c754039df3fa7ae8645c5",
    "parallel_parse": "18782213f1c21952dfadd5067c66ea4a49c11e2c083f5929054fbf8c49d61906",
}
COV_PARALLEL_PARSE_HELPER_SHA256 = "e555bcd2caeb4d18760d4db024d91a79bb2c60184b24ec596e42c848db85e1cf"
SENTRY_UTILS_SHA256 = {
    "stock": "e616a1e7338111d3064a06840286cc1d0ef8460ec5257b9983b8c18d78374f14",
    "fast_git": "fb8a2e314bdbfe5ecb658088443bd122ae54d9c62570531b36c3639d57ee197c",
}
INLINE_SNAPSHOT_FILES = {
    "inline_snapshot/__init__.py": ("c5ee53284f94c22e7141ab06adb1f156607edd87eb764e418b955e06c488b984", "90f9b418c3596adb67e67828991c9d9b153511632f8b3fac4aaad173f7b02ae1"),
    "inline_snapshot/pytest_plugin.py": ("fccb13e9912f7bcaa31a5520db120550732267c54a501ba72c452b1e573a14ee", "439540681a62ba699819cd50082e4f93280e7700f67a4a34cf78b4fa4834e7ab"),
    "inline_snapshot/_snapshot_session.py": ("e2afba96ffe32444373e1284f64ef10bdc47744314f00240a1ab8548ae1444d7", "49656c82bf508ee2081dcf49d81b105a2cd72e17f98e484b0ad736372c020b74"),
    "inline_snapshot/_global_state.py": ("dca5476230e339ee82aa35440b92fbc553064830ffd1e2ece668eeebe1758292", "02f773c62351829654ff5aaa7bf04da6503fa4f6e262a1318f9706a88d8a03f3"),
    "inline_snapshot/_types.py": ("a7b58b5bbd3055150c87ee1a7547545f9faf6af98be806d777d8d3e43567b0e2", "c4edf99eb1bb8839fc2c08e762d6092e2b0b59d8a2854a7ebf51192a49b1f890"),
    "inline_snapshot/_external/__init__.py": ("c1eac6b5d4fbde16ed4ab779e91def911967c630fc2c382905d71e7842fd2168", "9d809477796ff03d1d77a8bcf2f15f1ce0d899e461598d508a23d5e85404f121"),
    "inline_snapshot/_external/_diff.py": ("7e189ee1d3ff09a83b6a13701a3db59b417d9f5c72dbc723e20a5f8e6bbb32c1", "4dd053dda208339de076f61222ee20777d0ade1384a7d6164b2e907fa40563aa"),
    "inline_snapshot/_format.py": ("dea0147a0accc17f2150e4bf93f4e66275c8cc109e6e057d902f628d5e69a0c7", "beda5dcb2ae61d9d70301837d43fb040cd6cc431e0c57e746b0203754d2a6328"),
    "inline_snapshot/_problems.py": ("4dda982b845cd243eb3872e80406331c88e0b96de2a2caf3914d24be85501fe1", "aa8a9e8b44c7163c02fed1b62271ff7d48b458c5f57a02c86817f9575cfca479"),
}
LOGFIRE_LAZY_FILES = {
    "logfire/__init__.py": ("c91b95c2e0e6804bed1e4d025ce69d3d2b049c8601a9769cb4635207dae14aaf", "5312974dbb87e45334031607de35e2104b60d5c5b9303a8863fb1bfe3c63c804"),
    "logfire/testing.py": ("834a936e8b6be9bdad11f7006d6f4d9efded27d26962af3001fe4c5582e8613a", "3684db3842d70d34fdc52ec38ae23fc914b2f116971001a78e3de8584ca68e77"),
    "logfire/_internal/__init__.py": ("2204ecca37763c2b960870b05bce16975d8f111e95b2d93cfc67ab82cf7a6917", "86bd13d8a2913c936b48721563f59a72fe0c34be3646c791075a6c5f9e52fc4e"),
    "logfire/_internal/auth.py": ("fbfc3b01fda138c1979dfb9f604d3533a5ccf94b81a37c455af3efd13474d2d8", "e9d077e10a125f1fb4d17253ab41629a870e67e6907beed32f43b91ca2caa3be"),
    "logfire/_internal/config.py": ("9e7ea19f636ee60c51914d1c6e805ca1cdcac9c3a911ed7f9df65ffb630be5c7", "11f021f27efd3f1c6fd3100a760f7466ecd1f422b7a4aa03780d67aabdf08b78"),
    "logfire/_internal/config_params.py": ("22337598228ebdcabf36fd06cc79746aed0a97615a34ec9298346da135a2944e", "1089b2d840752a54f4840088a05336a08f40835ecd65ca3efa3c4b50431eabb5"),
    "logfire/_internal/integrations/pytest.py": ("68dd51af53d8a8ce86ad7e57b1b5229bc0fd94e287370e7d6aaec9928423cfc9", "095fa451820e21c115301ca8d5b7968786a2875488ac0d1f72ee69f393b38561"),
    "logfire/_internal/utils.py": ("1ead586c561a913cc0bdcede3120b549dec8ada76a9cd5ac74f049b7890d4d52", "a1f4ebcecaef69ed0515784eddcdd9eaaada302e928c45e11b64d2a1ec38725b"),
}
ANYIO_LAZY_FILES = {
    "anyio/__init__.py": ("1e2b5421fcef0288d279a1d5989f6b167f24ff223adc6eacfe350bd900a17f85", "9dfa9b5236fd55e3915e46b5f6e4b92766cda869604db9044791dd9b810ca1e4"),
    "anyio/abc/__init__.py": ("ea65a1725fe919786b8195473ff4c27ccbc85c83a9f66ae810533dd1f60253f5", "dbd04479c593297db3549bdd215e31cef9d1d75f798d6c8bdaa6b88acbda13d8"),
    "anyio/pytest_plugin.py": ("a5a32923f54c3507f66e2af42dfbe03295d28982681c3cd674a5154f2a079af4", "a28a384edff68d38e78cdec819e8169a8689c5253890f6834ec51ed7f605f89c"),
}
COV_CONTROL_SHA256 = {
    "stock": "f1448bd8b9237766d2f693c2626bb6888c4865e049b9f2b8f9ec3b29d1d4da3d",
    "lazy_reporters": "b7d8c34845714f635e8a877f0571ad4a85ff0b34dae9d767c188dbb9230cd030",
}
PYTEST_MAIN_SHA256 = {
    "stock": "8ee2725057ff1811e2ae9ebdf1befb7518195f8f333f9f8ca024d76a4b80780e",
    "direct_collect": "8d390bfc92baf30af2dd56bf4acbd6362a7a6ae269fb26d1304864eb83605557",
    "collect_cache": "7becb42bceb23e2d91bc6cbc93474f6802d86f76f5d2eace38b17627068003b7",
    "collect_cache+direct_collect": "14d76e71246a7477a159bee80885b18f98380a5d98c45785ec8790772be212d7",
}
PYTEST_PYTHON_SHA256 = {
    "stock": "b04488f5e46bf1ffe2e8344f81756e10b970dbfaf2f7f2f4d312becd6404df76",
    "direct_collect": "e1b0cba73e06d630ca2484b476d91882ccc208ceeab020e282c0ad43cc071e71",
}
FILES_SHA256 = {
    "stock": "ebe4741e0140c660b9ec355df59c3e715ef976a9bd17385ea4e61d212c058231",
    "winabs": "491321df6e9271baf9fe40ae3204b5f3f1e871e8e5f28cf2aded84ea23b10524",
}
NUMBITS_SHA256 = {
    "stock": "f9fc2e82d8bad8b5378a1e6316270c051fb63ba86e8fbf49c49a358dd3ac653c",
    "int_or": "9bad73fc535c9cf585673228ba2f62ca1bce940f6de38455e4a60104a5408d7b",
}
VARIANTS = {"stock": ("stock", "stock"), "reuse": ("reuse", "stock"), "combined": ("reuse", "bitmap")}
TIMINGS = ("coverage_report_time_s", "coverage_bitmap_read_time_s")
FINALPATH_SHA256 = "585ad4a9162b0690631d9bc764a35d8e64222cbd5c9a13163bc0fc90f396f3e8"
WIN_STDLIB_SHA256 = "03e15af2d3aaa0820662864e078e93a69817b8a3341ba7be96bda54131d702f3"
THREAD_FILES = {
    "anyio/from_thread.py": ("258b1b68268807f222b7a90d86d5d2b5e246b783dc43b9dcab49c8a5c7a522b8", "d6a3c69519d2c7e8e666971965c161da61271c47a89bba1994bb43fe6f658843"),
    "anyio/_backends/_asyncio.py": ("78ad23f0f2343bbcb76d7f1c501b1a7e858ff30b1747eb333fa722c8fe0c9249", "e3f1ddc90166ce5f06b10337ed3b823f9eae76351f5fd616966dfcaa6b63ef7f"),
    "pytest_timeout.py": ("a0bd61d881212d27a922b8fa008b79270a55bcbec467f948d2423a152d37233a", "c277f91d0c5ccff3e2756cf833ff0571bf150019450618988d0dac9bb8757770"),
    "coverage/inorout.py": ("e344ad3eac05e51461ceb54268d8e3feb197d40765c1ea85f16a254a23527eb6", "a7a8c1f24be1640ce1912cd7bc3855e06254f80427f7701a77897cf69c7a845b"),
    "_pytest/main.py": ("8ee2725057ff1811e2ae9ebdf1befb7518195f8f333f9f8ca024d76a4b80780e", "7becb42bceb23e2d91bc6cbc93474f6802d86f76f5d2eace38b17627068003b7"),
    "_pytest/config/__init__.py": ("98b05c2c37d09e1d5c05975efc2d9af98d4aff6ea47de410a8e93956420873c1", "d08a4397bb50e745b5cb4bf2923e78ac232bbaa5503dbbf862ec82cb13940cdc"),
}
COLLECT_PATHLIB_SHA256 = {
    "off": "c4b62c2dbadd2b5a208ba721f7ff330c2df095fa6e22681a6d35ac25456a881a",
    "on": "36d51c2053404c335df6e63f7b8bd18f4f08f37faf8bd0d3b8b65636efd6e5e7",
}
THREAD_HELPERS = {
    "hobl_thread_cache.py": "f9e3fe49145039e5f8eb222668dcb8ce4d534a4a473d4e856db52aed598e068a",
    "hobl_collect_cache.py": "c16112551e38c9fea44179f1865eb405559bf8fbbc0f61bf388444d3c6e6eab1",
}


def main_module_variant(collect_cache, file_dispatch="off"):
    parts = (["collect_cache"] if collect_cache == "on" else []) + (["direct_collect"] if file_dispatch == "on" else [])
    return "+".join(parts) or "stock"


def thread_sources(settings):
    files = {}
    if settings["anyio_thread_cache"] == "on":
        files.update({name: hashes[1] for name, hashes in THREAD_FILES.items() if name.startswith("anyio/")})
        files["anyio/_hobl_thread_cache.py"] = THREAD_HELPERS["hobl_thread_cache.py"]
    if settings["win_timeout_watchdog"] == "on":
        files["pytest_timeout.py"] = THREAD_FILES["pytest_timeout.py"][1]
    if settings["collect_stat_cache"] == "on":
        files.update({name: THREAD_FILES[name][1] for name in ("coverage/inorout.py", "_pytest/config/__init__.py")})
        files["_pytest/_hobl_collect_cache.py"] = THREAD_HELPERS["hobl_collect_cache.py"]
    if settings["collect_stat_cache"] == "on" or settings.get("xdist_file_dispatch") == "on":
        files["_pytest/main.py"] = PYTEST_MAIN_SHA256[main_module_variant(settings["collect_stat_cache"], settings.get("xdist_file_dispatch", "off"))]
    if settings.get("xdist_file_dispatch") == "on":
        files["_pytest/python.py"] = PYTEST_PYTHON_SHA256["direct_collect"]
    return files


def selected_pytest_hash(name, hashes, settings):
    if name == "pytest_parallel_rmrf" and settings["collect_stat_cache"] == "on":
        return COLLECT_PATHLIB_SHA256[settings[name]]
    return hashes[settings[name]]


def venv_symlink_identity(selection, probe=False):
    if selection == "off":
        return False
    if sys.platform != "win32" or sys.prefix == sys.base_prefix:
        raise ValueError("Venv symlink requires a Windows scenario venv")
    executable = Path(sys.executable)
    base = (Path(sys.base_prefix) / "python.exe").resolve(strict=True)
    if (not executable.is_symlink() or executable.resolve(strict=True) != base
            or executable.parent.parent != Path(sys.prefix) or not executable.with_name("python.exe.launcher.bak").is_file()):
        raise ValueError("The requested venv launcher symlink is not active or has no recovery backup")
    if probe:
        command = [sys.executable, "-I", "-B", "-c", "import json,os,sys; print(json.dumps([os.getpid(),sys.prefix]))"]
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            stdout, stderr = process.communicate(timeout=30)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()
            raise
        if process.returncode:
            raise RuntimeError(f"Venv single-process probe failed: {stderr}")
        pid, prefix = json.loads(stdout)
        if pid != process.pid or Path(prefix) != Path(sys.prefix):
            raise RuntimeError("Venv launcher spawned another process or changed sys.prefix")
    return True


def direct_git_identity(selection):
    found = shutil.which("git")
    if not found:
        return dict(win_direct_git=selection, win_direct_git_path="", win_direct_git_direct=False,
                    win_direct_git_status="missing", win_direct_git_effective="off")
    resolved = Path(found)
    is_direct = resolved.parent.name.lower() != "cmd"
    status = "direct" if is_direct else "wrapper"
    effective = "on" if (selection == "on" and is_direct) else "off"
    return dict(win_direct_git=selection, win_direct_git_path=str(resolved), win_direct_git_direct=is_direct,
                win_direct_git_status=status, win_direct_git_effective=effective)


def check_source(path, expected):
    data = path.read_bytes()
    # Windows wheels can ship CRLF. Attest normalized source and record the actual file digest.
    normalized = hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest()
    if normalized != expected:
        raise ValueError(f"Unexpected source at {path}: LF SHA-256 {normalized}, expected {expected}")
    return hashlib.sha256(data).hexdigest()


def venv_package(project, module, version):
    dist = distribution(project)
    package = Path(dist.locate_file(module)).resolve(strict=True)
    if dist.version != version or sys.prefix == sys.base_prefix or not package.is_relative_to(Path(sys.prefix).resolve()):
        raise ValueError(f"Expected the scenario venv's {project} {version}, got {dist.version} at {package}")
    return package


def apply_delta(git, overlay, target, patch_name, strip):
    target.write_bytes(target.read_bytes().replace(b"\r\n", b"\n"))
    delta = Path(__file__).with_name(patch_name).read_text(encoding="utf-8")
    subprocess.run([git, "-c", "core.autocrlf=false", "apply", "--no-index", f"-p{strip}", "-"],
                   cwd=overlay, input=delta.encode("utf-8"), check=True)


def load_helper(name):
    # Runners use -I, so sibling helpers must not depend on sys.path.
    spec = spec_from_file_location(name, Path(__file__).with_name(name + ".py"))
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def prepare_realpath(git, overlay, variant):
    import marshal
    import ntpath
    from types import CodeType
    realpath = load_helper("hobl_realpath_lab")

    version = realpath.check_runtime()
    source_hashes = realpath.SOURCE_SHA256[version]
    code_hashes = realpath.CODE_SHA256[version]
    frozen = ntpath.realpath.__code__
    source = Path(ntpath.__file__).resolve(strict=True)
    check_source(source, source_hashes["stock"])
    root = overlay / "realpath"
    root.mkdir()
    (root / "receipts").mkdir()
    target = root / "ntpath.py"
    shutil.copyfile(source, target)

    def function_code():
        module = compile(target.read_bytes(), frozen.co_filename, "exec", dont_inherit=True, optimize=0)
        code, = (value for value in module.co_consts if isinstance(value, CodeType)
                 and value.co_name == "realpath" and "_getfinalpathname" in value.co_names)
        return code

    if (frozen.co_filename != "<frozen ntpath>" or function_code() != frozen
            or realpath.digest(marshal.dumps(frozen, 2)) != code_hashes["stock"]):
        raise RuntimeError("Installed ntpath source does not match the original frozen realpath")
    if variant == "exact":
        apply_delta(git, root, target, realpath.PATCHES[version], 2)
    check_source(target, source_hashes[variant])
    payload = marshal.dumps(function_code(), 2)
    if realpath.digest(payload) != code_hashes[variant]:
        raise RuntimeError("Prepared realpath code does not match its verified SHA-256")
    (root / "code.bin").write_bytes(payload)
    (root / "settings.json").write_text(json.dumps(
        {"variant": variant, "python": sys.executable, "python_version": list(version)}), encoding="utf-8")
    package = overlay / "coverage"
    shutil.copyfile(Path(__file__).with_name("hobl_realpath_lab.py"), package / "_hobl_realpath_lab.py")
    with (package / "__init__.py").open("a", encoding="utf-8") as stream:
        stream.write("\nfrom . import _hobl_realpath_lab\n_hobl_realpath_lab.activate()\n")


def prepare_proactor(git, overlay):
    import sysconfig
    helper = load_helper("hobl_proactor_lab")
    version = helper.check_runtime()
    stock_hashes = helper.STOCK_SHA256[version]
    patched_hashes = helper.IOCP_SHA256[version]
    source = Path(sysconfig.get_path("stdlib")) / "asyncio"
    root = overlay / "proactor"
    root.mkdir()
    (root / "receipts").mkdir()
    for name, digest in stock_hashes.items():
        check_source(source / name, digest)
        shutil.copyfile(source / name, root / name)
        (root / name).write_bytes((root / name).read_bytes().replace(b"\r\n", b"\n"))
    apply_delta(git, root, root / "windows_events.py", helper.PATCHES[version], 3)
    for name, digest in patched_hashes.items():
        check_source(root / name, digest)
    (root / "settings.json").write_text(json.dumps(
        {"variant": "iocp", "python": sys.executable, "hashes": patched_hashes,
         "python_version": list(version)}), encoding="utf-8")
    shutil.copyfile(Path(__file__).with_name("hobl_proactor_lab.py"), overlay / "_hobl_proactor_lab.py")


def prepare_startup(overlay, proactor_wakeup, win_nt_finalpath, win_fast_platform="off", win_lazy_mimetypes="off"):
    modules = []
    if proactor_wakeup == "iocp":
        modules.append(("_hobl_proactor_lab", "IOCP"))
    if win_nt_finalpath == "on":
        source = Path(__file__).with_name("hobl_finalpath_lab.py")
        check_source(source, FINALPATH_SHA256)
        load_helper("hobl_finalpath_lab").check_runtime()
        target = overlay / "_hobl_finalpath_lab.py"
        shutil.copyfile(source, target)
        if not compileall.compile_file(target, quiet=1, force=True):
            raise RuntimeError(f"Cannot precompile NT final-path helper: {target}")
        modules.append(("_hobl_finalpath_lab", "NT final-path"))
    stdlib = win_fast_platform == "on" or win_lazy_mimetypes == "on"
    if stdlib:
        source = Path(__file__).with_name("hobl_win_stdlib_lab.py")
        check_source(source, WIN_STDLIB_SHA256)
        shutil.copyfile(source, overlay / "_hobl_win_stdlib_lab.py")
        modules.insert(0, ("_hobl_win_stdlib_lab", "Windows stdlib"))
    if not modules:
        return
    # site normally prints and suppresses Exception; turn activation failures into a fatal startup error.
    startup = "".join(
        f"try:\n    import {module}\n    {module}.activate("
        + (f"win_fast_platform={win_fast_platform == 'on'}, win_lazy_mimetypes={win_lazy_mimetypes == 'on'}" if module == "_hobl_win_stdlib_lab" else "")
        + ")\n"
        f"except Exception as error:\n    raise SystemExit(' ERROR - {label} startup activation: ' + str(error)) from error\n"
        for module, label in modules)
    (overlay / "sitecustomize.py").write_text(startup, encoding="utf-8")


def check_finalpath_loaded(overlay):
    import ntpath
    helper = sys.modules.get("_hobl_finalpath_lab")
    location = overlay / "_hobl_finalpath_lab.py"
    if (helper is None or Path(helper.__file__).resolve(strict=True) != location
            or ntpath._getfinalpathname is not helper._nt_getfinalpathname
            or helper._nt_getfinalpathname.__code__.co_filename != str(location)):
        raise RuntimeError("The requested NT final-path overlay did not activate")
    check_source(location, FINALPATH_SHA256)


def xdist_manager_variant(parallel, early_exit, file_dispatch="off", parallel_parse="off"):
    parts = ((["parallel"] if parallel == "on" else [])
             + (["early_exit"] if early_exit == "on" else [])
             + (["file_dispatch"] if file_dispatch == "on" else [])
             + (["parallel_parse"] if parallel_parse == "on" else []))
    return "+".join(parts) or "stock"


def xdist_session_variant(early_exit, no_dup_cov, file_dispatch="off", parallel_parse="off"):
    parts = ((["early_exit"] if early_exit == "on" else [])
             + (["no_dup_cov"] if no_dup_cov == "on" else [])
             + (["file_dispatch"] if file_dispatch == "on" else [])
             + (["defer_teardown"] if (early_exit == "off" and parallel_parse == "on") else []))
    return "+".join(parts) or "stock"


def cov_plugin_variant(early_exit, no_dup_cov, parallel_parse="off"):
    parts = ((["early_exit"] if early_exit == "on" else [])
             + (["no_dup_cov"] if no_dup_cov == "on" else [])
             + (["parallel_parse"] if parallel_parse == "on" else []))
    return "+".join(parts) or "stock"


_SOCKETSERVER_INIT_ANCHOR = (
    "        self.__is_shut_down = threading.Event()\n"
    "        self.__shutdown_request = False\n"
)
_SOCKETSERVER_INIT_PATCHED = (
    "        self.__is_shut_down = threading.Event()\n"
    "        self.__shutdown_request = False\n"
    "        self.__wakeup_lock = threading.Lock()\n"
    "        self.__wakeup_writer = None\n"
)
_SOCKETSERVER_LOOP_ANCHOR = """\
        self.__is_shut_down.clear()
        try:
            # XXX: Consider using another file descriptor or connecting to the
            # socket to wake this up instead of polling. Polling reduces our
            # responsiveness to a shutdown request and wastes cpu at all other
            # times.
            with _ServerSelector() as selector:
                selector.register(self, selectors.EVENT_READ)

                while not self.__shutdown_request:
                    ready = selector.select(poll_interval)
                    # bpo-35017: shutdown() called during select(), exit immediately.
                    if self.__shutdown_request:
                        break
                    if ready:
                        self._handle_request_noblock()

                    self.service_actions()
        finally:
            self.__shutdown_request = False
            self.__is_shut_down.set()

    def shutdown(self):
        \"\"\"Stops the serve_forever loop.

        Blocks until the loop has finished. This must be called while
        serve_forever() is running in another thread, or it will
        deadlock.
        \"\"\"
        self.__shutdown_request = True
        self.__is_shut_down.wait()
"""
_SOCKETSERVER_LOOP_PATCHED = """\
        self.__is_shut_down.clear()
        if not hasattr(self, '_BaseServer__wakeup_lock'):
            self.__wakeup_lock = threading.Lock()
            self.__wakeup_writer = None
        wakeup_r = None
        wakeup_w = None
        try:
            try:
                if os.name != 'nt':
                    wakeup_r, wakeup_w = os.pipe()
                    os.set_blocking(wakeup_r, False)
                    os.set_blocking(wakeup_w, False)
                else:
                    wakeup_r, wakeup_w = socket.socketpair()
                    wakeup_r.setblocking(False)
                    wakeup_w.setblocking(False)
            except OSError:
                for fd in (wakeup_r, wakeup_w):
                    if fd is not None:
                        try:
                            if isinstance(fd, int):
                                os.close(fd)
                            else:
                                fd.close()
                        except OSError:
                            pass
                wakeup_r = None
                wakeup_w = None
            with _ServerSelector() as selector:
                selector.register(self, selectors.EVENT_READ)
                if wakeup_r is not None:
                    selector.register(wakeup_r, selectors.EVENT_READ)
                with self.__wakeup_lock:
                    self.__wakeup_writer = wakeup_w
                    already_shut_down = self.__shutdown_request

                while not already_shut_down and not self.__shutdown_request:
                    ready = selector.select(poll_interval)
                    # bpo-35017: shutdown() called during select(), exit immediately.
                    if self.__shutdown_request:
                        break
                    if wakeup_r is not None and any(key.fileobj == wakeup_r for key, _ in ready):
                        try:
                            if isinstance(wakeup_r, int):
                                os.read(wakeup_r, 64)
                            else:
                                wakeup_r.recv(64)
                        except OSError:
                            pass
                    if ready and (wakeup_r is None or any(key.fileobj is self for key, _ in ready)):
                        self._handle_request_noblock()

                    self.service_actions()
        finally:
            with self.__wakeup_lock:
                self.__wakeup_writer = None
            for fd in (wakeup_r, wakeup_w):
                if fd is not None:
                    try:
                        if isinstance(fd, int):
                            os.close(fd)
                        else:
                            fd.close()
                    except OSError:
                        pass
            self.__shutdown_request = False
            self.__is_shut_down.set()

    def shutdown(self):
        \"\"\"Stops the serve_forever loop.

        Blocks until the loop has finished. This must be called while
        serve_forever() is running in another thread, or it will
        deadlock.
        \"\"\"
        lock = getattr(self, '_BaseServer__wakeup_lock', None)
        if lock is not None:
            with lock:
                self.__shutdown_request = True
                w = self.__wakeup_writer
                if w is not None:
                    try:
                        if isinstance(w, int):
                            os.write(w, b"\\x00")
                        else:
                            w.send(b"\\x00")
                    except OSError:
                        pass
        else:
            self.__shutdown_request = True
        self.__is_shut_down.wait()
"""


def _stdlib_socketserver_path():
    import sysconfig
    path = Path(sysconfig.get_path("stdlib")) / "socketserver.py"
    if not path.is_file():
        raise FileNotFoundError(f"Stdlib socketserver.py not found at {path}")
    return path


def patch_socketserver_source(text):
    normalized = text.replace("\r\n", "\n")
    for label, anchor, replacement in (
        ("BaseServer.__init__", _SOCKETSERVER_INIT_ANCHOR, _SOCKETSERVER_INIT_PATCHED),
        ("BaseServer.serve_forever/shutdown", _SOCKETSERVER_LOOP_ANCHOR, _SOCKETSERVER_LOOP_PATCHED),
    ):
        count = normalized.count(anchor)
        if count != 1:
            raise ValueError(f"Expected 1 occurrence of {label} anchor in stdlib socketserver.py, found {count}")
        normalized = normalized.replace(anchor, replacement, 1)
    return normalized


def expected_socketserver_bytes():
    source = _stdlib_socketserver_path().read_text(encoding="utf-8")
    return patch_socketserver_source(source).encode("utf-8")


def prepare_socketserver(overlay):
    data = expected_socketserver_bytes()
    target = overlay / "socketserver.py"
    target.write_bytes(data)
    if not compileall.compile_file(target, quiet=1, force=True):
        raise RuntimeError(f"Cannot precompile patched socketserver.py: {target}")
    return hashlib.sha256(data).hexdigest()


def verify_socketserver_overlay(overlay):
    target = overlay / "socketserver.py"
    if not target.is_file():
        raise ValueError(f"Patched socketserver.py missing from overlay: {target}")
    expected_lf = hashlib.sha256(expected_socketserver_bytes()).hexdigest()
    return check_source(target, expected_lf)


def xdist_remote_variant(fast_exit, file_dispatch="off", parallel_parse="off", pcore_worker="off"):
    parts = ((["fast_exit"] if fast_exit == "on" else [])
             + (["file_dispatch"] if file_dispatch == "on" else [])
             + (["parallel_parse"] if parallel_parse == "on" else [])
             + (["pcore_worker"] if pcore_worker == "on" else []))
    return "+".join(parts) or "stock"


def prepare(overlay, cov_winabs="off", realpath_variant="off", proactor_wakeup="off", cov_numbits="off",
            cov_sqlite_keepopen="off", xdist_parallel_start="off", xdist_early_exit="off", cov_buffered_lines="off",
            xdist_no_dup_cov="off", win_nt_finalpath="off", protobuf_upb="off", protobuf_cache=None, protobuf_index_url=None,
            cov_sysmon="off", xdist_fast_worker_exit="off",
            cov_bulk_combine="off", pytest_no_double_gc="off", pytest_fast_ctrl_exit="off", pytest_parallel_rmrf="off",
            win_fast_platform="off", win_lazy_mimetypes="off",
            win_timeout_watchdog="off", win_venv_symlink="off", anyio_thread_cache="off", collect_stat_cache="off",
            xdist_fast_loadgroup="off", win_direct_git="off", xdist_file_dispatch="off",
            argon2_neon="off", argon2_cache=None, argon2_index_url=None,
            socketserver_wakeup="off", xdist_fast_discover="off", cov_fast_parser="off",
            cov_parallel_parse="off", win_pcore_serial="off", sentry_fast_git="off",
            inline_snapshot_lazy="off", logfire_lazy="off", anyio_lazy="off", cov_lazy_reporters="off"):
    if overlay.name not in VARIANTS:
        raise ValueError(f"Unknown coverage lab variant: {overlay.name}")
    if (cov_winabs not in ("off", "on") or realpath_variant not in ("off", "stock", "exact")
            or proactor_wakeup not in ("off", "iocp") or cov_numbits not in ("off", "on")
            or cov_sqlite_keepopen not in ("off", "on") or xdist_parallel_start not in ("off", "on")
            or xdist_early_exit not in ("off", "on") or cov_buffered_lines not in ("off", "on")
            or xdist_no_dup_cov not in ("off", "on") or win_nt_finalpath not in ("off", "on")
            or protobuf_upb not in ("off", "on") or cov_sysmon not in ("off", "on")
            or xdist_fast_worker_exit not in ("off", "on")
            or argon2_neon not in ("off", "on", "pool")
            or any(value not in ("off", "on") for value in (cov_bulk_combine, pytest_no_double_gc, pytest_fast_ctrl_exit, pytest_parallel_rmrf,
                                                            win_fast_platform, win_lazy_mimetypes,
                                                            win_timeout_watchdog, win_venv_symlink, anyio_thread_cache, collect_stat_cache,
                                                            xdist_fast_loadgroup, win_direct_git, xdist_file_dispatch,
                                                            socketserver_wakeup, xdist_fast_discover, cov_fast_parser,
                                                            cov_parallel_parse, win_pcore_serial, sentry_fast_git,
                                                            inline_snapshot_lazy, logfire_lazy, anyio_lazy, cov_lazy_reporters))):
        raise ValueError("Invalid Windows path optimization selection")
    if (cov_winabs != "off" or realpath_variant != "off" or proactor_wakeup != "off" or win_nt_finalpath != "off") and sys.platform != "win32":
        raise ValueError("Path optimizations require Windows")
    if win_pcore_serial == "on" and sys.platform != "win32":
        raise ValueError("win_pcore_serial requires native Windows")
    if protobuf_upb == "on":
        load_helper("hobl_protobuf_upb").check_runtime()
    if argon2_neon != "off":
        load_helper("hobl_argon2_neon").check_runtime(check_sources=True, variant=argon2_neon)
    if pytest_parallel_rmrf == "on" and sys.platform != "win32":
        raise ValueError("Parallel pytest removal requires native Windows")
    if "on" in (win_fast_platform, win_lazy_mimetypes) and sys.platform != "win32":
        raise ValueError("Windows stdlib overlays require native Windows")
    if "on" in (win_timeout_watchdog, win_venv_symlink, win_direct_git) and sys.platform != "win32":
        raise ValueError("Watchdog/venv symlink/direct Git controls require native Windows")
    venv_symlink_identity(win_venv_symlink, probe=True)
    thread_settings = dict(win_timeout_watchdog=win_timeout_watchdog, win_venv_symlink=win_venv_symlink,
                           anyio_thread_cache=anyio_thread_cache, collect_stat_cache=collect_stat_cache,
                           xdist_file_dispatch=xdist_file_dispatch)
    pytest_settings = dict(pytest_no_double_gc=pytest_no_double_gc, pytest_fast_ctrl_exit=pytest_fast_ctrl_exit,
                           pytest_parallel_rmrf=pytest_parallel_rmrf)
    report, reader = VARIANTS[overlay.name]
    pytest_cov = venv_package("pytest-cov", "pytest_cov", "7.1.0")
    coverage = venv_package("coverage", "coverage", "7.17.2")
    check_source(pytest_cov / "engine.py", ENGINE_SHA256["stock"])
    check_source(pytest_cov / "plugin.py", PLUGIN_SHA256["stock"])
    check_source(coverage / "core.py", CORE_SHA256["stock"])
    check_source(coverage / "sysmon.py", SYSMON_SHA256["stock"])
    check_source(coverage / "sqldata.py", SQLDATA_SHA256["stock"])
    check_source(coverage / "files.py", FILES_SHA256["stock"])
    check_source(coverage / "numbits.py", NUMBITS_SHA256["stock"])
    check_source(coverage / "sqlitedb.py", SQLITEDB_SHA256["stock"])
    check_source(coverage / "collector.py", COLLECTOR_SHA256["stock"])
    check_source(coverage / "data.py", DATA_SHA256["off"])
    check_source(coverage / "parser.py", PARSER_SHA256["stock"])
    check_source(coverage / "python.py", COV_PYTHON_SHA256["stock"])
    check_source(coverage / "control.py", COV_CONTROL_SHA256["stock"])
    git = shutil.which("git")
    if not git:
        raise FileNotFoundError("Git is required for the FastAPI coverage experiment")
    revision = subprocess.check_output([git, "rev-parse", "HEAD"], text=True).strip()
    if revision != "5add7a458d629b07311d48261f696b5ac2bb9a5f" or distribution("fastapi").version != "0.162.5":
        raise ValueError(f"Expected FastAPI 0.162.5 checkout and venv; found HEAD {revision}. Re-run FastAPI prep.")

    overlay.mkdir()  # Never reuse compiled bytecode or an earlier run's receipt.
    for package in (pytest_cov, coverage):
        shutil.copytree(package, overlay / package.name, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    for name, (relative, patch_name, hashes) in PYTEST_PATCHES.items():
        if pytest_settings[name] == "on":
            package_name = Path(relative).parts[0]
            package = venv_package("pytest", package_name, "9.1.1")
            if not (overlay / package_name).exists():
                shutil.copytree(package, overlay / package_name, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
            target = overlay / relative
            check_source(target, hashes["off"])
            apply_delta(git, overlay, target, patch_name, 1)
            check_source(target, hashes["on"])
    if collect_stat_cache == "on":
        package = venv_package("pytest", "_pytest", "9.1.1")
        if not (overlay / "_pytest").exists():
            shutil.copytree(package, overlay / "_pytest", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        for relative in ("coverage/inorout.py", "_pytest/main.py", "_pytest/config/__init__.py"):
            check_source(overlay / relative, THREAD_FILES[relative][0])
        apply_delta(git, overlay, overlay / "coverage" / "inorout.py", "coverage-inorout-fast.patch", 1)
        apply_delta(git, overlay, overlay / "_pytest" / "main.py", "pytest-collect-stat-cache.patch", 1)
        source = Path(__file__).with_name("hobl_collect_cache.py")
        check_source(source, THREAD_HELPERS[source.name])
        shutil.copyfile(source, overlay / "_pytest" / "_hobl_collect_cache.py")
    if xdist_file_dispatch == "on":
        package = venv_package("pytest", "_pytest", "9.1.1")
        if not (overlay / "_pytest").exists():
            shutil.copytree(package, overlay / "_pytest", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        pytest_main = overlay / "_pytest" / "main.py"
        pytest_python = overlay / "_pytest" / "python.py"
        check_source(pytest_main, PYTEST_MAIN_SHA256["collect_cache" if collect_stat_cache == "on" else "stock"])
        check_source(pytest_python, PYTEST_PYTHON_SHA256["stock"])
        pytest_python.write_bytes(pytest_python.read_bytes().replace(b"\r\n", b"\n"))
        apply_delta(git, overlay, pytest_main, "pytest-direct-file-collect.patch", 1)
    if anyio_thread_cache == "on":
        package = venv_package("anyio", "anyio", "4.14.2")
        for relative in ("from_thread.py", "_backends/_asyncio.py"):
            check_source(package / relative, THREAD_FILES["anyio/" + relative][0])
        shutil.copytree(package, overlay / "anyio", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        apply_delta(git, overlay, overlay / "anyio" / "from_thread.py", "anyio-thread-cache.patch", 1)
        source = Path(__file__).with_name("hobl_thread_cache.py")
        check_source(source, THREAD_HELPERS[source.name])
        shutil.copyfile(source, overlay / "anyio" / "_hobl_thread_cache.py")
    if anyio_lazy == "on":
        if not (overlay / "anyio").exists():
            package = venv_package("anyio", "anyio", "4.14.2")
            shutil.copytree(package, overlay / "anyio", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        for rel, (stock_hash, _) in ANYIO_LAZY_FILES.items():
            check_source(overlay / rel, stock_hash)
            target = overlay / rel
            target.write_bytes(target.read_bytes().replace(b"\r\n", b"\n"))
        apply_delta(git, overlay, overlay / "anyio" / "pytest_plugin.py", "anyio-lazy.patch", 1)
        for rel, (_, patched_hash) in ANYIO_LAZY_FILES.items():
            check_source(overlay / rel, patched_hash)
    if win_timeout_watchdog == "on":
        source = venv_package("pytest-timeout", "pytest_timeout.py", "2.4.0")
        check_source(source, THREAD_FILES["pytest_timeout.py"][0])
        shutil.copyfile(source, overlay / "pytest_timeout.py")
        apply_delta(git, overlay, overlay / "pytest_timeout.py", "pytest-timeout-watchdog.patch", 1)
    for relative, digest in thread_sources(thread_settings).items():
        check_source(overlay / relative, digest)
    if "on" in (xdist_parallel_start, xdist_early_exit, xdist_no_dup_cov, xdist_fast_worker_exit, xdist_fast_loadgroup, xdist_file_dispatch, cov_parallel_parse, win_pcore_serial):
        xdist = venv_package("pytest-xdist", "xdist", "3.8.0")
        check_source(xdist / "workermanage.py", WORKERMANAGE_SHA256["stock"])
        check_source(xdist / "dsession.py", DSESSION_SHA256["stock"])
        check_source(xdist / "remote.py", REMOTE_SHA256["stock"])
        check_source(xdist / "scheduler" / "loadscope.py", LOADSCOPE_SHA256["stock"])
        shutil.copytree(xdist, overlay / "xdist", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        manager = overlay / "xdist" / "workermanage.py"
        dsession = overlay / "xdist" / "dsession.py"
        loadscope = overlay / "xdist" / "scheduler" / "loadscope.py"
        remote = overlay / "xdist" / "remote.py"
        for target in (manager, dsession, remote, loadscope):
            target.write_bytes(target.read_bytes().replace(b"\r\n", b"\n"))
        if xdist_parallel_start == "on":
            apply_delta(git, overlay, manager, "xdist-parallel-start.patch", 1)
        if xdist_early_exit == "on":
            apply_delta(git, overlay, dsession, "xdist-early-exit.patch", 1)
        if xdist_no_dup_cov == "on":
            apply_delta(git, overlay, dsession, "xdist-no-dup-cov.patch", 1)
        if xdist_fast_worker_exit == "on":
            apply_delta(git, overlay, remote, "xdist-fast-worker-exit.patch", 1)
        if xdist_fast_loadgroup == "on":
            apply_delta(git, overlay, loadscope, "xdist-fast-loadgroup.patch", 1)
        if xdist_file_dispatch == "on":
            apply_delta(git, overlay, dsession, "xdist-file-dispatch.patch", 1)
            helper_src = Path(__file__).with_name("hobl_xdist_file_dispatch.py")
            check_source(helper_src, FILE_DISPATCH_HELPER_SHA256)
            shutil.copyfile(helper_src, overlay / "xdist" / "_hobl_file_dispatch.py")
            check_source(overlay / "xdist" / "_hobl_file_dispatch.py", FILE_DISPATCH_HELPER_SHA256)
        if cov_parallel_parse == "on":
            apply_delta(git, overlay, manager, "xdist-workermanage-parallel-parse.patch", 1)
            if xdist_early_exit == "off":
                apply_delta(git, overlay, dsession, "xdist-dsession-defer-teardown.patch", 1)
            apply_delta(git, overlay, remote, "xdist-remote-parallel-parse.patch", 1)
            if xdist_fast_worker_exit == "off":
                apply_delta(git, overlay, remote, "xdist-remote-parallel-parse-tail.patch", 1)
            pp_src = Path(__file__).with_name("hobl_cov_parallel_parse.py")
            check_source(pp_src, COV_PARALLEL_PARSE_HELPER_SHA256)
            shutil.copyfile(pp_src, overlay / "_hobl_cov_parallel_parse.py")
            check_source(overlay / "_hobl_cov_parallel_parse.py", COV_PARALLEL_PARSE_HELPER_SHA256)
        if win_pcore_serial == "on":
            apply_delta(git, overlay, remote, "xdist-win-pcore-worker.patch", 1)
        check_source(remote, REMOTE_SHA256[xdist_remote_variant(xdist_fast_worker_exit, xdist_file_dispatch, cov_parallel_parse, win_pcore_serial)])
        check_source(manager, WORKERMANAGE_SHA256[xdist_manager_variant(xdist_parallel_start, xdist_early_exit, xdist_file_dispatch, cov_parallel_parse)])
        check_source(dsession, DSESSION_SHA256[xdist_session_variant(xdist_early_exit, xdist_no_dup_cov, xdist_file_dispatch, cov_parallel_parse)])
        check_source(loadscope, LOADSCOPE_SHA256["fast_loadgroup" if xdist_fast_loadgroup == "on" else "stock"])
    engine = overlay / "pytest_cov" / "engine.py"
    sqldata = overlay / "coverage" / "sqldata.py"
    files = overlay / "coverage" / "files.py"
    numbits = overlay / "coverage" / "numbits.py"
    sqlitedb = overlay / "coverage" / "sqlitedb.py"
    collector = overlay / "coverage" / "collector.py"
    core = overlay / "coverage" / "core.py"
    sysmon = overlay / "coverage" / "sysmon.py"
    plugin = overlay / "pytest_cov" / "plugin.py"
    if cov_sysmon == "on":
        sysmon.write_bytes(sysmon.read_bytes().replace(b"\r\n", b"\n"))
        apply_delta(git, overlay, core, "coverage-sysmon-ctx.patch", 1)
    tracer_variant = "sysmon" if cov_sysmon == "on" else "stock"
    check_source(core, CORE_SHA256[tracer_variant])
    check_source(sysmon, SYSMON_SHA256[tracer_variant])
    if xdist_no_dup_cov == "on":
        apply_delta(git, overlay, plugin, "pytest-cov-no-dup-worker.patch", 1)
    if xdist_early_exit == "on":
        apply_delta(git, overlay, plugin, "pytest-cov-early-exit.patch", 1)
    if cov_parallel_parse == "on":
        apply_delta(git, overlay, plugin, "pytest-cov-parallel-parse.patch", 1)
    check_source(plugin, PLUGIN_SHA256[cov_plugin_variant(xdist_early_exit, xdist_no_dup_cov, cov_parallel_parse)])
    if report == "reuse":
        apply_delta(git, overlay, engine, "report-reuse.patch", 2)
    if cov_bulk_combine == "on":
        apply_delta(git, overlay, overlay / "coverage" / "data.py", "coverage-bulk-combine.patch", 1)
        apply_delta(git, overlay, engine, "pytest-cov-inc-combine.patch", 1)
    if reader == "bitmap":
        apply_delta(git, overlay, sqldata, "coverage-bitmap.patch", 1)
    if cov_winabs == "on":
        apply_delta(git, overlay, files, "coverage-winabs.patch", 1)
    if cov_numbits == "on":
        apply_delta(git, overlay, numbits, "coverage-numbits.patch", 1)
    if cov_sqlite_keepopen == "on":
        sqldata.write_bytes(sqldata.read_bytes().replace(b"\r\n", b"\n"))
        apply_delta(git, overlay, sqlitedb, "coverage-sqlite-keepopen.patch", 1)
    if cov_buffered_lines == "on":
        sqldata.write_bytes(sqldata.read_bytes().replace(b"\r\n", b"\n"))
        apply_delta(git, overlay, collector, "coverage-buffered-lines.patch", 1)
    cov_parser = overlay / "coverage" / "parser.py"
    if cov_fast_parser == "on":
        cov_parser.write_bytes(cov_parser.read_bytes().replace(b"\r\n", b"\n"))
        apply_delta(git, overlay, cov_parser, "coverage-parser-fast.patch", 1)
    check_source(cov_parser, PARSER_SHA256["fast_parser" if cov_fast_parser == "on" else "stock"])
    cov_python = overlay / "coverage" / "python.py"
    if cov_parallel_parse == "on":
        cov_python.write_bytes(cov_python.read_bytes().replace(b"\r\n", b"\n"))
        apply_delta(git, overlay, cov_python, "coverage-parallel-parse.patch", 1)
    check_source(cov_python, COV_PYTHON_SHA256["parallel_parse" if cov_parallel_parse == "on" else "stock"])
    cov_control = overlay / "coverage" / "control.py"
    if cov_lazy_reporters == "on":
        cov_control.write_bytes(cov_control.read_bytes().replace(b"\r\n", b"\n"))
        apply_delta(git, overlay, cov_control, "coverage-lazy-reporters.patch", 1)
    check_source(cov_control, COV_CONTROL_SHA256["lazy_reporters" if cov_lazy_reporters == "on" else "stock"])
    if sentry_fast_git == "on":
        sentry_pkg = venv_package("sentry-sdk", "sentry_sdk", "2.70.0")
        check_source(sentry_pkg / "utils.py", SENTRY_UTILS_SHA256["stock"])
        shutil.copytree(sentry_pkg, overlay / "sentry_sdk", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        sentry_utils = overlay / "sentry_sdk" / "utils.py"
        sentry_utils.write_bytes(sentry_utils.read_bytes().replace(b"\r\n", b"\n"))
        apply_delta(git, overlay, sentry_utils, "sentry-fast-git.patch", 1)
        check_source(sentry_utils, SENTRY_UTILS_SHA256["fast_git"])
    if inline_snapshot_lazy == "on":
        isnap_pkg = venv_package("inline-snapshot", "inline_snapshot", "0.35.4")
        for rel, (stock_hash, _) in INLINE_SNAPSHOT_FILES.items():
            check_source(isnap_pkg.parent / rel, stock_hash)
        shutil.copytree(isnap_pkg, overlay / "inline_snapshot", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        for rel in INLINE_SNAPSHOT_FILES:
            target = overlay / rel
            target.write_bytes(target.read_bytes().replace(b"\r\n", b"\n"))
        apply_delta(git, overlay, overlay / "inline_snapshot" / "pytest_plugin.py", "inline-snapshot-lazy.patch", 1)
        for rel, (_, patched_hash) in INLINE_SNAPSHOT_FILES.items():
            check_source(overlay / rel, patched_hash)
    if logfire_lazy == "on":
        logfire_pkg = venv_package("logfire", "logfire", "5.3.0")
        for rel, (stock_hash, _) in LOGFIRE_LAZY_FILES.items():
            check_source(logfire_pkg.parent / rel, stock_hash)
        shutil.copytree(logfire_pkg, overlay / "logfire", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        for rel in LOGFIRE_LAZY_FILES:
            target = overlay / rel
            target.write_bytes(target.read_bytes().replace(b"\r\n", b"\n"))
        apply_delta(git, overlay, overlay / "logfire" / "__init__.py", "logfire-lazy.patch", 1)
        for rel, (_, patched_hash) in LOGFIRE_LAZY_FILES.items():
            check_source(overlay / rel, patched_hash)
    check_source(engine, ENGINE_SHA256[report + ("+bulk" if cov_bulk_combine == "on" else "")])
    check_source(overlay / "coverage" / "data.py", DATA_SHA256[cov_bulk_combine])
    data_variant = reader + ("+keepopen" if cov_sqlite_keepopen == "on" else "") + ("+buffered" if cov_buffered_lines == "on" else "")
    check_source(sqldata, SQLDATA_SHA256[data_variant])
    check_source(collector, COLLECTOR_SHA256["buffered" if cov_buffered_lines == "on" else "stock"])
    check_source(sqlitedb, SQLITEDB_SHA256["keepopen" if cov_sqlite_keepopen == "on" else "stock"])
    check_source(files, FILES_SHA256["winabs" if cov_winabs == "on" else "stock"])
    check_source(numbits, NUMBITS_SHA256["int_or" if cov_numbits == "on" else "stock"])
    if realpath_variant != "off":
        prepare_realpath(git, overlay, realpath_variant)
    if proactor_wakeup == "iocp":
        prepare_proactor(git, overlay)
    prepare_startup(overlay, proactor_wakeup, win_nt_finalpath, win_fast_platform, win_lazy_mimetypes)
    if protobuf_upb == "on":
        load_helper("hobl_protobuf_upb").prepare(overlay, protobuf_cache, protobuf_index_url)
        shutil.copyfile(Path(__file__).with_name("hobl_protobuf_upb.py"), overlay / "hobl_protobuf_upb.py")
    if argon2_neon != "off":
        load_helper("hobl_argon2_neon").prepare(overlay, argon2_cache, argon2_index_url, variant=argon2_neon)
        shutil.copyfile(Path(__file__).with_name("hobl_argon2_neon.py"), overlay / "hobl_argon2_neon.py")
    if socketserver_wakeup == "on":
        prepare_socketserver(overlay)
    (overlay / "settings.json").write_text(json.dumps(
        {"cov_winabs": cov_winabs, "realpath_variant": realpath_variant, "proactor_wakeup": proactor_wakeup,
         "cov_numbits": cov_numbits, "cov_sqlite_keepopen": cov_sqlite_keepopen,
         "xdist_parallel_start": xdist_parallel_start, "xdist_early_exit": xdist_early_exit,
         "cov_buffered_lines": cov_buffered_lines, "xdist_no_dup_cov": xdist_no_dup_cov,
         "win_nt_finalpath": win_nt_finalpath, "protobuf_upb": protobuf_upb,
         "cov_sysmon": cov_sysmon, "xdist_fast_worker_exit": xdist_fast_worker_exit,
         "cov_bulk_combine": cov_bulk_combine, **pytest_settings,
         "win_fast_platform": win_fast_platform, "win_lazy_mimetypes": win_lazy_mimetypes,
         **thread_settings,
         "xdist_fast_loadgroup": xdist_fast_loadgroup, "win_direct_git": win_direct_git,
         "argon2_neon": argon2_neon,
         "socketserver_wakeup": socketserver_wakeup,
         "xdist_fast_discover": xdist_fast_discover,
         "cov_fast_parser": cov_fast_parser,
         "cov_parallel_parse": cov_parallel_parse,
         "win_pcore_serial": win_pcore_serial,
         "sentry_fast_git": sentry_fast_git,
         "inline_snapshot_lazy": inline_snapshot_lazy,
         "logfire_lazy": logfire_lazy,
         "anyio_lazy": anyio_lazy,
         "cov_lazy_reporters": cov_lazy_reporters}), encoding="utf-8")
    if "on" in (win_fast_platform, win_lazy_mimetypes,
                win_timeout_watchdog, win_venv_symlink, anyio_thread_cache, collect_stat_cache,
                xdist_fast_loadgroup, win_direct_git, xdist_file_dispatch):
        (overlay / "runtime_receipts").mkdir()
    shutil.copyfile(__file__, overlay / Path(__file__).name)
    (overlay / "source.txt").write_text(str(Path.cwd().resolve()), encoding="utf-8")
    for package in ("coverage", "pytest_cov", "xdist", "_pytest", "pytest", "anyio", "sentry_sdk", "inline_snapshot", "logfire"):
        path = overlay / package
        if path.is_dir() and not compileall.compile_dir(path, quiet=1, force=True):
            raise RuntimeError(f"Cannot precompile the verified overlay package: {path}")
    if (overlay / "_hobl_cov_parallel_parse.py").exists():
        if not compileall.compile_file(overlay / "_hobl_cov_parallel_parse.py", quiet=1, force=True):
            raise RuntimeError("Cannot precompile parallel coverage parse helper")
    if (overlay / "pytest_timeout.py").exists() and not compileall.compile_file(overlay / "pytest_timeout.py", quiet=1, force=True):
        raise RuntimeError("Cannot precompile timeout watchdog")
    if (overlay / "_hobl_win_stdlib_lab.py").exists():
        if not compileall.compile_file(overlay / "_hobl_win_stdlib_lab.py", quiet=1, force=True):
            raise RuntimeError("Cannot precompile Windows stdlib helper")
    print(f"Prepared {overlay.name} in {overlay} from {pytest_cov} and {coverage}")


def identity(overlay, cov_winabs="off", realpath_variant="off", proactor_wakeup="off", cov_numbits="off",
             cov_sqlite_keepopen="off", xdist_parallel_start="off", xdist_early_exit="off", cov_buffered_lines="off",
             xdist_no_dup_cov="off", win_nt_finalpath="off", protobuf_upb="off", cov_sysmon="off", xdist_fast_worker_exit="off",
             cov_bulk_combine="off", pytest_no_double_gc="off",
             pytest_fast_ctrl_exit="off", pytest_parallel_rmrf="off",
             win_fast_platform="off", win_lazy_mimetypes="off",
             win_timeout_watchdog="off", win_venv_symlink="off", anyio_thread_cache="off", collect_stat_cache="off",
             xdist_fast_loadgroup="off", win_direct_git="off", xdist_file_dispatch="off", argon2_neon="off",
             socketserver_wakeup="off", xdist_fast_discover="off", cov_fast_parser="off",
             cov_parallel_parse="off", win_pcore_serial="off", sentry_fast_git="off",
             inline_snapshot_lazy="off", logfire_lazy="off", anyio_lazy="off", cov_lazy_reporters="off"):
    settings = json.loads((overlay / "settings.json").read_text(encoding="utf-8"))
    if settings != {"cov_winabs": cov_winabs, "realpath_variant": realpath_variant, "proactor_wakeup": proactor_wakeup,
                    "cov_numbits": cov_numbits, "cov_sqlite_keepopen": cov_sqlite_keepopen,
                    "xdist_parallel_start": xdist_parallel_start, "xdist_early_exit": xdist_early_exit,
                    "cov_buffered_lines": cov_buffered_lines, "xdist_no_dup_cov": xdist_no_dup_cov,
                    "win_nt_finalpath": win_nt_finalpath, "protobuf_upb": protobuf_upb,
                    "cov_sysmon": cov_sysmon, "xdist_fast_worker_exit": xdist_fast_worker_exit,
                    "cov_bulk_combine": cov_bulk_combine,
                    "pytest_no_double_gc": pytest_no_double_gc, "pytest_fast_ctrl_exit": pytest_fast_ctrl_exit,
                    "pytest_parallel_rmrf": pytest_parallel_rmrf,
                    "win_fast_platform": win_fast_platform, "win_lazy_mimetypes": win_lazy_mimetypes,
                    "win_timeout_watchdog": win_timeout_watchdog, "win_venv_symlink": win_venv_symlink,
                    "anyio_thread_cache": anyio_thread_cache, "collect_stat_cache": collect_stat_cache,
                    "xdist_fast_loadgroup": xdist_fast_loadgroup, "win_direct_git": win_direct_git,
                    "xdist_file_dispatch": xdist_file_dispatch, "argon2_neon": argon2_neon,
                    "socketserver_wakeup": socketserver_wakeup,
                    "xdist_fast_discover": xdist_fast_discover,
                    "cov_fast_parser": cov_fast_parser,
                    "cov_parallel_parse": cov_parallel_parse,
                    "win_pcore_serial": win_pcore_serial,
                    "sentry_fast_git": sentry_fast_git,
                    "inline_snapshot_lazy": inline_snapshot_lazy,
                    "logfire_lazy": logfire_lazy,
                    "anyio_lazy": anyio_lazy,
                    "cov_lazy_reporters": cov_lazy_reporters}:
        raise ValueError("Overlay path settings do not match requested variants")
    report, reader = VARIANTS[overlay.name]
    engine = overlay / "pytest_cov" / "engine.py"
    sqldata = overlay / "coverage" / "sqldata.py"
    files = overlay / "coverage" / "files.py"
    files_variant = "winabs" if cov_winabs == "on" else "stock"
    numbits = overlay / "coverage" / "numbits.py"
    numbits_variant = "int_or" if cov_numbits == "on" else "stock"
    sqldata_variant = reader + ("+keepopen" if cov_sqlite_keepopen == "on" else "") + ("+buffered" if cov_buffered_lines == "on" else "")
    sqlitedb = overlay / "coverage" / "sqlitedb.py"
    sqlitedb_variant = "keepopen" if cov_sqlite_keepopen == "on" else "stock"
    collector = overlay / "coverage" / "collector.py"
    collector_variant = "buffered" if cov_buffered_lines == "on" else "stock"
    core = overlay / "coverage" / "core.py"
    sysmon = overlay / "coverage" / "sysmon.py"
    tracer_variant = "sysmon" if cov_sysmon == "on" else "stock"
    plugin = overlay / "pytest_cov" / "plugin.py"
    plugin_variant = cov_plugin_variant(xdist_early_exit, xdist_no_dup_cov, cov_parallel_parse)
    result = dict(variant=overlay.name, pytest_cov="7.1.0", report_variant=report,
                cov_sysmon=cov_sysmon, tracer_class="SysMonitor" if cov_sysmon == "on" else "CTracer",
                core_sha256=check_source(core, CORE_SHA256[tracer_variant]), core_path=str(core),
                sysmon_sha256=check_source(sysmon, SYSMON_SHA256[tracer_variant]), sysmon_path=str(sysmon),
                pytest_cov_plugin_variant=plugin_variant, pytest_cov_plugin_path=str(plugin),
                pytest_cov_plugin_sha256=check_source(plugin, PLUGIN_SHA256[plugin_variant]),
                xdist_fast_worker_exit=xdist_fast_worker_exit,
                engine_sha256=check_source(engine, ENGINE_SHA256[report + ("+bulk" if cov_bulk_combine == "on" else "")]), engine_path=str(engine),
                cov_bulk_combine=cov_bulk_combine, data_path=str(overlay / "coverage" / "data.py"),
                data_sha256=check_source(overlay / "coverage" / "data.py", DATA_SHA256[cov_bulk_combine]),
                coverage_py="7.17.2", reader_variant=reader,
                sqldata_sha256=check_source(sqldata, SQLDATA_SHA256[sqldata_variant]), sqldata_path=str(sqldata),
                sqldata_variant=sqldata_variant, cov_sqlite_keepopen=cov_sqlite_keepopen,
                sqlitedb_variant=sqlitedb_variant, sqlitedb_sha256=check_source(sqlitedb, SQLITEDB_SHA256[sqlitedb_variant]),
                sqlitedb_path=str(sqlitedb),
                cov_buffered_lines=cov_buffered_lines, collector_variant=collector_variant,
                collector_sha256=check_source(collector, COLLECTOR_SHA256[collector_variant]), collector_path=str(collector),
                cov_winabs=cov_winabs, files_variant=files_variant,
                files_sha256=check_source(files, FILES_SHA256[files_variant]), files_path=str(files),
                realpath_variant=realpath_variant, proactor_wakeup=proactor_wakeup,
                cov_numbits=cov_numbits, numbits_variant=numbits_variant,
                numbits_sha256=check_source(numbits, NUMBITS_SHA256[numbits_variant]), numbits_path=str(numbits),
                python=sys.version.split()[0], python_executable=sys.executable,
                xdist_parallel_start=xdist_parallel_start, xdist_early_exit=xdist_early_exit,
                xdist_no_dup_cov=xdist_no_dup_cov, win_nt_finalpath=win_nt_finalpath, protobuf_upb=protobuf_upb)
    result.update(pytest_no_double_gc=pytest_no_double_gc, pytest_fast_ctrl_exit=pytest_fast_ctrl_exit,
                  pytest_parallel_rmrf=pytest_parallel_rmrf)
    result.update(win_fast_platform=win_fast_platform, win_lazy_mimetypes=win_lazy_mimetypes)
    helper = overlay / "_hobl_win_stdlib_lab.py"
    if "on" in (win_fast_platform, win_lazy_mimetypes):
        result.update(win_stdlib_path=str(helper), win_stdlib_sha256=check_source(helper, WIN_STDLIB_SHA256))
    elif helper.exists():
        raise ValueError("Disabled Windows stdlib overlay must not contain a startup helper")
    result.update(win_timeout_watchdog=win_timeout_watchdog, win_venv_symlink=win_venv_symlink,
                  anyio_thread_cache=anyio_thread_cache, collect_stat_cache=collect_stat_cache,
                  venv_symlink_active=win_venv_symlink == "on",
                  xdist_fast_loadgroup=xdist_fast_loadgroup, win_direct_git=win_direct_git,
                  xdist_file_dispatch=xdist_file_dispatch)
    result["thread_sources"] = {relative: check_source(overlay / relative, digest)
                                for relative, digest in thread_sources(settings).items()}
    for package, needed in (("_pytest", "on" in (pytest_no_double_gc, pytest_parallel_rmrf, collect_stat_cache, xdist_file_dispatch)),
                            ("pytest", pytest_fast_ctrl_exit == "on"), ("anyio", anyio_thread_cache == "on" or anyio_lazy == "on"),
                            ("pytest_timeout.py", win_timeout_watchdog == "on")):
        if (overlay / package).exists() != needed:
            raise ValueError(f"Unexpected pytest package staging: {package}")
    for name, (relative, _, hashes) in PYTEST_PATCHES.items():
        path = overlay / relative
        if path.exists():
            result[name + "_path"] = str(path)
            result[name + "_sha256"] = check_source(path, selected_pytest_hash(name, hashes, settings))
            result["pytest"] = "9.1.1"
    if xdist_file_dispatch == "on":
        pm_variant = main_module_variant(collect_stat_cache, xdist_file_dispatch)
        result.update(pytest_main_variant=pm_variant,
                      pytest_main_sha256=check_source(overlay / "_pytest" / "main.py", PYTEST_MAIN_SHA256[pm_variant]),
                      pytest_python_variant="direct_collect",
                      pytest_python_sha256=check_source(overlay / "_pytest" / "python.py", PYTEST_PYTHON_SHA256["direct_collect"]))
    if protobuf_upb == "on":
        result.update(load_helper("hobl_protobuf_upb").identity(overlay))
    elif (overlay / "google").exists():
        raise ValueError("Disabled protobuf overlay must not contain a google namespace")
    result["argon2_neon"] = argon2_neon
    if argon2_neon != "off":
        result.update(load_helper("hobl_argon2_neon").identity(overlay, expected_variant=argon2_neon))
    elif (overlay / "_argon2_cffi_bindings").exists():
        raise ValueError("Disabled Argon2 NEON overlay must not contain _argon2_cffi_bindings")
    result["socketserver_wakeup"] = socketserver_wakeup
    if socketserver_wakeup == "on":
        result.update(
            socketserver_path=str(overlay / "socketserver.py"),
            socketserver_sha256=verify_socketserver_overlay(overlay),
        )
    elif (overlay / "socketserver.py").exists():
        raise ValueError("Disabled socketserver_wakeup overlay must not contain socketserver.py")
    result["xdist_fast_discover"] = xdist_fast_discover
    cov_parser = overlay / "coverage" / "parser.py"
    parser_variant = "fast_parser" if cov_fast_parser == "on" else "stock"
    result.update(
        cov_fast_parser=cov_fast_parser,
        parser_variant=parser_variant,
        parser_sha256=check_source(cov_parser, PARSER_SHA256[parser_variant]),
        parser_path=str(cov_parser),
    )
    cov_python = overlay / "coverage" / "python.py"
    cov_python_variant = "parallel_parse" if cov_parallel_parse == "on" else "stock"
    result.update(
        cov_parallel_parse=cov_parallel_parse,
        cov_python_variant=cov_python_variant,
        cov_python_sha256=check_source(cov_python, COV_PYTHON_SHA256[cov_python_variant]),
        cov_python_path=str(cov_python),
    )
    pp_helper = overlay / "_hobl_cov_parallel_parse.py"
    if cov_parallel_parse == "on":
        result.update(
            cov_parallel_parse_helper_path=str(pp_helper),
            cov_parallel_parse_helper_sha256=check_source(pp_helper, COV_PARALLEL_PARSE_HELPER_SHA256),
        )
    elif pp_helper.exists():
        raise ValueError("Disabled cov_parallel_parse overlay must not contain _hobl_cov_parallel_parse.py")
    result["win_pcore_serial"] = win_pcore_serial
    result["sentry_fast_git"] = sentry_fast_git
    if sentry_fast_git == "on":
        sentry_utils = overlay / "sentry_sdk" / "utils.py"
        result.update(
            sentry_utils_path=str(sentry_utils),
            sentry_utils_sha256=check_source(sentry_utils, SENTRY_UTILS_SHA256["fast_git"]),
        )
    elif (overlay / "sentry_sdk").exists():
        raise ValueError("Disabled sentry_fast_git overlay must not contain sentry_sdk")
    result["inline_snapshot_lazy"] = inline_snapshot_lazy
    if inline_snapshot_lazy == "on":
        result["inline_snapshot_hashes"] = {
            rel: check_source(overlay / rel, patched_hash)
            for rel, (_, patched_hash) in INLINE_SNAPSHOT_FILES.items()
        }
        result["inline_snapshot_plugin_path"] = str(overlay / "inline_snapshot" / "pytest_plugin.py")
    elif (overlay / "inline_snapshot").exists():
        raise ValueError("Disabled inline_snapshot_lazy overlay must not contain inline_snapshot")
    result["logfire_lazy"] = logfire_lazy
    if logfire_lazy == "on":
        result["logfire_lazy_hashes"] = {
            rel: check_source(overlay / rel, patched_hash)
            for rel, (_, patched_hash) in LOGFIRE_LAZY_FILES.items()
        }
        result["logfire_testing_path"] = str(overlay / "logfire" / "testing.py")
    elif (overlay / "logfire").exists():
        raise ValueError("Disabled logfire_lazy overlay must not contain logfire")
    result["anyio_lazy"] = anyio_lazy
    if anyio_lazy == "on":
        result["anyio_lazy_hashes"] = {
            rel: check_source(overlay / rel, patched_hash)
            for rel, (_, patched_hash) in ANYIO_LAZY_FILES.items()
        }
        result["anyio_pytest_plugin_path"] = str(overlay / "anyio" / "pytest_plugin.py")
    elif (overlay / "anyio").exists():
        for rel, (stock_hash, _) in ANYIO_LAZY_FILES.items():
            check_source(overlay / rel, stock_hash)
    cov_control = overlay / "coverage" / "control.py"
    cov_control_variant = "lazy_reporters" if cov_lazy_reporters == "on" else "stock"
    result.update(
        cov_lazy_reporters=cov_lazy_reporters,
        cov_control_variant=cov_control_variant,
        cov_control_sha256=check_source(cov_control, COV_CONTROL_SHA256[cov_control_variant]),
        cov_control_path=str(cov_control),
    )
    if win_nt_finalpath == "on":
        helper = overlay / "_hobl_finalpath_lab.py"
        result.update(finalpath_path=str(helper), finalpath_sha256=check_source(helper, FINALPATH_SHA256))
    if "on" in (xdist_parallel_start, xdist_early_exit, xdist_no_dup_cov, xdist_fast_worker_exit, xdist_fast_loadgroup, xdist_file_dispatch, cov_parallel_parse, win_pcore_serial):
        manager = overlay / "xdist" / "workermanage.py"
        kind = xdist_manager_variant(xdist_parallel_start, xdist_early_exit, xdist_file_dispatch, cov_parallel_parse)
        dsession = overlay / "xdist" / "dsession.py"
        dsession_kind = xdist_session_variant(xdist_early_exit, xdist_no_dup_cov, xdist_file_dispatch, cov_parallel_parse)
        remote = overlay / "xdist" / "remote.py"
        remote_kind = xdist_remote_variant(xdist_fast_worker_exit, xdist_file_dispatch, cov_parallel_parse, win_pcore_serial)
        loadscope = overlay / "xdist" / "scheduler" / "loadscope.py"
        loadscope_kind = "fast_loadgroup" if xdist_fast_loadgroup == "on" else "stock"
        result.update(xdist_workermanage_variant=kind, xdist_workermanage_path=str(manager),
                      xdist_remote_variant=remote_kind, xdist_remote_path=str(remote),
                      xdist_remote_sha256=check_source(remote, REMOTE_SHA256[remote_kind]),
                      xdist_workermanage_sha256=check_source(manager, WORKERMANAGE_SHA256[kind]),
                      xdist_dsession_variant=dsession_kind, xdist_dsession_path=str(dsession),
                      xdist_dsession_sha256=check_source(dsession, DSESSION_SHA256[dsession_kind]),
                      xdist_loadscope_variant=loadscope_kind, xdist_loadscope_path=str(loadscope),
                      xdist_loadscope_sha256=check_source(loadscope, LOADSCOPE_SHA256[loadscope_kind]))
        fd_helper = overlay / "xdist" / "_hobl_file_dispatch.py"
        if xdist_file_dispatch == "on":
            result.update(xdist_file_dispatch_path=str(fd_helper),
                          xdist_file_dispatch_sha256=check_source(fd_helper, FILE_DISPATCH_HELPER_SHA256))
        elif fd_helper.exists():
            raise ValueError("Disabled file-dispatch overlay must not contain _hobl_file_dispatch.py")
    return result


def timed_report(controller, data_class, receipt, path):
    summary = controller.summary

    def measure(stream):
        if controller.cov.config.branch:
            raise RuntimeError("FastAPI bitmap timing requires line coverage, not branch coverage")
        lines = data_class.lines
        bitmap_ns = 0

        def timed_lines(data, filename):
            nonlocal bitmap_ns
            start = perf_counter_ns()
            try:
                return lines(data, filename)
            finally:
                bitmap_ns += perf_counter_ns() - start

        # Bracket reads only during the controller's report, never collection or worker execution.
        data_class.lines = timed_lines
        try:
            start = perf_counter_ns()
            total = summary(stream)
            report_ns = perf_counter_ns() - start
        finally:
            data_class.lines = lines
        measured = dict(receipt, coverage_report_time_s=report_ns / 1e9,
                        coverage_bitmap_read_time_s=bitmap_ns / 1e9)
        pp_stats = getattr(controller, "_hobl_parallel_parse_stats", None)
        if pp_stats is not None:
            measured["cov_parallel_parse_stats"] = pp_stats
        pending = path.with_suffix(".tmp")
        pending.write_text(json.dumps(measured), encoding="utf-8")
        pending.replace(path)
        return total

    return measure


def _apply_and_probe_exec_priority(ensure_foreground=False):
    """Apply Windows HIGH_PRIORITY_CLASS + HighQoS (and optional foreground console) and probe state."""
    mode = (os.environ.get("HOBL_EXEC_PRIORITY") or "off").strip().lower()
    info = {
        "exec_priority": mode,
        "priority_class": None,
        "priority_class_hex": None,
        "power_throttling_disabled": None,
        "console_hwnd": None,
        "foreground_hwnd": None,
        "is_foreground_console": False,
    }
    if sys.platform != "win32":
        return info
    try:
        import ctypes

        class _ProcessPowerThrottlingState(ctypes.Structure):
            _fields_ = [
                ("Version", ctypes.c_uint32),
                ("ControlMask", ctypes.c_uint32),
                ("StateMask", ctypes.c_uint32),
            ]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32.GetCurrentProcess.argtypes = []
        kernel32.GetCurrentProcess.restype = ctypes.c_void_p
        kernel32.GetPriorityClass.argtypes = [ctypes.c_void_p]
        kernel32.GetPriorityClass.restype = ctypes.c_uint32
        kernel32.SetPriorityClass.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        kernel32.SetPriorityClass.restype = ctypes.c_int
        kernel32.SetProcessInformation.argtypes = [
            ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32,
        ]
        kernel32.SetProcessInformation.restype = ctypes.c_int
        kernel32.GetConsoleWindow.argtypes = []
        kernel32.GetConsoleWindow.restype = ctypes.c_void_p
        kernel32.AllocConsole.argtypes = []
        kernel32.AllocConsole.restype = ctypes.c_int
        kernel32.FreeConsole.argtypes = []
        kernel32.FreeConsole.restype = ctypes.c_int
        kernel32.GetStdHandle.argtypes = [ctypes.c_int]
        kernel32.GetStdHandle.restype = ctypes.c_void_p
        kernel32.SetStdHandle.argtypes = [ctypes.c_int, ctypes.c_void_p]
        kernel32.SetStdHandle.restype = ctypes.c_int
        kernel32.GetFileType.argtypes = [ctypes.c_void_p]
        kernel32.GetFileType.restype = ctypes.c_uint32
        kernel32.GetCurrentThreadId.argtypes = []
        kernel32.GetCurrentThreadId.restype = ctypes.c_uint32
        user32.GetForegroundWindow.argtypes = []
        user32.GetForegroundWindow.restype = ctypes.c_void_p
        user32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
        user32.ShowWindow.restype = ctypes.c_int
        user32.BringWindowToTop.argtypes = [ctypes.c_void_p]
        user32.BringWindowToTop.restype = ctypes.c_int
        user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
        user32.SetForegroundWindow.restype = ctypes.c_int
        user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
        user32.GetWindowThreadProcessId.restype = ctypes.c_uint32
        user32.AttachThreadInput.argtypes = [ctypes.c_uint32, ctypes.c_uint32, ctypes.c_int]
        user32.AttachThreadInput.restype = ctypes.c_int

        hproc = kernel32.GetCurrentProcess()
        if mode in ("high", "foreground_high"):
            kernel32.SetPriorityClass(hproc, 0x80)
            state = _ProcessPowerThrottlingState(1, 1, 0)
            ok = kernel32.SetProcessInformation(hproc, 4, ctypes.byref(state), ctypes.sizeof(state))
            info["power_throttling_disabled"] = bool(ok)
        if ensure_foreground and mode in ("foreground", "foreground_high"):
            console_hwnd = kernel32.GetConsoleWindow()
            if not console_hwnd:
                saved = [(idx, kernel32.GetStdHandle(idx)) for idx in (-10, -11, -12)]
                saved = [(idx, h) for idx, h in saved if h and kernel32.GetFileType(h) in (1, 3)]
                allocated = bool(kernel32.AllocConsole())
                if not allocated and ctypes.get_last_error() == 5:
                    kernel32.FreeConsole()
                    allocated = bool(kernel32.AllocConsole())
                if allocated:
                    for idx, h in saved:
                        kernel32.SetStdHandle(idx, h)
                console_hwnd = kernel32.GetConsoleWindow()
            if console_hwnd:
                user32.ShowWindow(console_hwnd, 9)
                user32.BringWindowToTop(console_hwnd)
                user32.SetForegroundWindow(console_hwnd)
                fg = user32.GetForegroundWindow()
                if fg and fg != console_hwnd:
                    fg_pid = ctypes.c_uint32(0)
                    fg_tid = user32.GetWindowThreadProcessId(fg, ctypes.byref(fg_pid))
                    cur_tid = kernel32.GetCurrentThreadId()
                    if fg_tid and fg_tid != cur_tid:
                        attached = bool(user32.AttachThreadInput(cur_tid, fg_tid, 1))
                        try:
                            user32.ShowWindow(console_hwnd, 9)
                            user32.BringWindowToTop(console_hwnd)
                            user32.SetForegroundWindow(console_hwnd)
                        finally:
                            if attached:
                                user32.AttachThreadInput(cur_tid, fg_tid, 0)
        prio = int(kernel32.GetPriorityClass(hproc))
        console_hwnd = int(kernel32.GetConsoleWindow() or 0)
        fg_hwnd = int(user32.GetForegroundWindow() or 0)
        cpu_set_count = None
        try:
            kernel32.GetProcessDefaultCpuSets.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32)]
            kernel32.GetProcessDefaultCpuSets.restype = ctypes.c_int
            req = ctypes.c_uint32(0)
            kernel32.GetProcessDefaultCpuSets(hproc, None, 0, ctypes.byref(req))
            cpu_set_count = int(req.value)
        except Exception:
            pass
        info.update(
            priority_class=prio,
            priority_class_hex=hex(prio),
            console_hwnd=console_hwnd,
            foreground_hwnd=fg_hwnd,
            is_foreground_console=bool(console_hwnd != 0 and console_hwnd == fg_hwnd),
            default_cpu_set_count=cpu_set_count,
        )
    except Exception as error:
        info["error"] = str(error)
    return info


def _apply_win_pcore_controller():
    """Pin the pytest controller process to highest-EfficiencyClass P-cores on Windows."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.GetCurrentProcess.restype = ctypes.c_void_p
        k32.SetProcessDefaultCpuSets.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32]
        k32.SetProcessDefaultCpuSets.restype = ctypes.c_int
        raw_ids = (os.environ.get("HOBL_WIN_PCORE_IDS") or "").strip()
        ids = []
        if raw_ids:
            ids = [int(tok) for tok in raw_ids.split(",") if tok.strip().isdigit()]
        if not ids:
            k32.GetSystemCpuSetInformation.argtypes = [
                ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p, ctypes.c_uint32,
            ]
            k32.GetSystemCpuSetInformation.restype = ctypes.c_int
            needed = ctypes.c_uint32(0)
            k32.GetSystemCpuSetInformation(None, 0, ctypes.byref(needed), None, 0)
            if needed.value > 0:
                buf = (ctypes.c_ubyte * needed.value)()
                used = ctypes.c_uint32(0)
                if k32.GetSystemCpuSetInformation(buf, needed.value, ctypes.byref(used), None, 0):
                    raw = bytes(buf[:used.value])
                    by_eff = {}
                    off = 0
                    while off + 8 <= len(raw):
                        size = int.from_bytes(raw[off:off + 4], "little")
                        rec_type = int.from_bytes(raw[off + 4:off + 8], "little")
                        if size < 8 or off + size > len(raw):
                            break
                        if rec_type == 0 and size >= 24:
                            cid = int.from_bytes(raw[off + 8:off + 12], "little")
                            eff = raw[off + 18]
                            by_eff.setdefault(eff, []).append(cid)
                        off += size
                    if by_eff:
                        ids = sorted(by_eff[max(by_eff)], reverse=True)
        if ids:
            arr = (ctypes.c_uint32 * len(ids))(*ids)
            k32.SetProcessDefaultCpuSets(k32.GetCurrentProcess(), arr, len(ids))
    except Exception:
        pass


def pytest_configure(config):
    """Apply controller priority/foreground console, P-core sets, and env switches before xdist starts workers."""
    if os.environ.get("PYTEST_CURRENT_TEST") or hasattr(config, "workerinput"):
        return
    overlay = Path(__file__).resolve().parent
    settings_path = overlay / "settings.json"
    source_path = overlay / "source.txt"
    if settings_path.is_file() and source_path.is_file():
        try:
            if config.rootpath.resolve() == Path(source_path.read_text(encoding="utf-8")):
                settings = json.loads(settings_path.read_text(encoding="utf-8"))
                os.environ["HOBL_XDIST_FAST_DISCOVER"] = settings.get("xdist_fast_discover", "off")
                os.environ["HOBL_COV_PARALLEL_PARSE"] = settings.get("cov_parallel_parse", "off")
                os.environ["HOBL_WIN_PCORE_SERIAL"] = settings.get("win_pcore_serial", "off")
        except (OSError, ValueError):
            pass
    if (os.environ.get("HOBL_WIN_PCORE_SERIAL") or "off").strip().lower() == "on":
        _apply_win_pcore_controller()
    mode = (os.environ.get("HOBL_EXEC_PRIORITY") or "off").strip().lower()
    if mode in ("high", "foreground", "foreground_high"):
        _apply_and_probe_exec_priority(ensure_foreground=True)


def pytest_sessionstart(session):
    """Receipt from the actual controller, not an independent preflight import."""
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return
    overlay = Path(__file__).resolve().parent
    if session.config.rootpath.resolve() != Path((overlay / "source.txt").read_text(encoding="utf-8")):
        return
    exec_info = _apply_and_probe_exec_priority()
    try:
        worker_input = getattr(session.config, "workerinput", None)
        exec_role = worker_input["workerid"] if worker_input else "controller"
        exec_dir = overlay / "exec_priority_receipts"
        exec_dir.mkdir(exist_ok=True)
        (exec_dir / f"{exec_role}.json").write_text(json.dumps(exec_info), encoding="utf-8")
    except Exception:
        pass
    settings = json.loads((overlay / "settings.json").read_text(encoding="utf-8"))
    symlink_active = venv_symlink_identity(settings["win_venv_symlink"])
    for relative, digest in thread_sources(settings).items():
        module_name = relative.removesuffix(".py").replace("/", ".").removesuffix(".__init__")
        loaded = Path(import_module(module_name).__file__).resolve(strict=True)
        if loaded != overlay / relative:
            raise RuntimeError(f"Thread/collection optimization loaded outside the overlay: {loaded}")
        check_source(loaded, digest)
    if "on" in (settings["win_fast_platform"], settings["win_lazy_mimetypes"]):
        helper = sys.modules.get("_hobl_win_stdlib_lab")
        expected = overlay / "_hobl_win_stdlib_lab.py"
        if helper is None or Path(helper.__file__).resolve() != expected:
            raise RuntimeError("Windows stdlib startup hook did not activate")
        check_source(expected, WIN_STDLIB_SHA256)
        helper.verify(settings["win_fast_platform"] == "on", settings["win_lazy_mimetypes"] == "on")
    if (overlay / "runtime_receipts").exists():
        worker = getattr(session.config, "workerinput", None)
        role = worker["workerid"] if worker else "controller"
        if role != "controller" and (not role.startswith("gw") or not role[2:].isdigit()):
            raise RuntimeError("Unexpected pytest worker identity")
        git_info = direct_git_identity(settings["win_direct_git"])
        receipt = dict(win_fast_platform=settings["win_fast_platform"], win_lazy_mimetypes=settings["win_lazy_mimetypes"],
                       win_venv_symlink=settings["win_venv_symlink"], venv_symlink_active=symlink_active,
                       win_timeout_watchdog=settings["win_timeout_watchdog"], anyio_thread_cache=settings["anyio_thread_cache"],
                       collect_stat_cache=settings["collect_stat_cache"],
                       xdist_fast_loadgroup=settings["xdist_fast_loadgroup"],
                       xdist_file_dispatch=settings["xdist_file_dispatch"], **git_info,
                       workers=worker.get("workercount", 0) if worker else (getattr(session.config.option, "numprocesses", 0) or 0))
        (overlay / "runtime_receipts" / f"{role}.json").write_text(json.dumps(receipt), encoding="utf-8")
    if settings["protobuf_upb"] == "on":
        load_helper("hobl_protobuf_upb").verify_loaded(overlay)
    elif (overlay / "google").exists():
        raise RuntimeError("Disabled protobuf overlay must not contain a google namespace")
    if settings["argon2_neon"] != "off":
        load_helper("hobl_argon2_neon").verify_loaded(overlay, expected_variant=settings["argon2_neon"])
    elif (overlay / "_argon2_cffi_bindings").exists():
        raise RuntimeError("Disabled Argon2 NEON overlay must not contain _argon2_cffi_bindings")
    if settings["socketserver_wakeup"] == "on":
        verify_socketserver_overlay(overlay)
        loaded_ss = sys.modules.get("socketserver")
        if loaded_ss is not None and Path(loaded_ss.__file__).resolve(strict=True) != overlay / "socketserver.py":
            raise RuntimeError(f"pytest loaded {loaded_ss.__file__}, not the patched socketserver overlay")
    elif (overlay / "socketserver.py").exists():
        raise RuntimeError("Disabled socketserver_wakeup overlay must not contain socketserver.py")
    if settings["sentry_fast_git"] == "on":
        sentry_utils = overlay / "sentry_sdk" / "utils.py"
        check_source(sentry_utils, SENTRY_UTILS_SHA256["fast_git"])
        loaded_sentry = sys.modules.get("sentry_sdk.utils")
        if loaded_sentry is not None and Path(loaded_sentry.__file__).resolve(strict=True) != sentry_utils:
            raise RuntimeError(f"pytest loaded {loaded_sentry.__file__}, not the patched sentry_sdk.utils overlay")
    elif (overlay / "sentry_sdk").exists():
        raise RuntimeError("Disabled sentry_fast_git overlay must not contain sentry_sdk")
    if settings["inline_snapshot_lazy"] == "on":
        for rel, (_, patched_hash) in INLINE_SNAPSHOT_FILES.items():
            check_source(overlay / rel, patched_hash)
        loaded_isnap = sys.modules.get("inline_snapshot.pytest_plugin")
        if loaded_isnap is not None and Path(loaded_isnap.__file__).resolve(strict=True) != overlay / "inline_snapshot" / "pytest_plugin.py":
            raise RuntimeError(f"pytest loaded {loaded_isnap.__file__}, not the patched inline_snapshot overlay")
    elif (overlay / "inline_snapshot").exists():
        raise RuntimeError("Disabled inline_snapshot_lazy overlay must not contain inline_snapshot")
    if settings["logfire_lazy"] == "on":
        for rel, (_, patched_hash) in LOGFIRE_LAZY_FILES.items():
            check_source(overlay / rel, patched_hash)
        for mod_name, rel in (("logfire.testing", "logfire/testing.py"),
                              ("logfire._internal.integrations.pytest", "logfire/_internal/integrations/pytest.py")):
            loaded_lf = sys.modules.get(mod_name)
            if loaded_lf is not None and Path(loaded_lf.__file__).resolve(strict=True) != overlay / rel:
                raise RuntimeError(f"pytest loaded {loaded_lf.__file__}, not the patched {mod_name} overlay")
    elif (overlay / "logfire").exists():
        raise RuntimeError("Disabled logfire_lazy overlay must not contain logfire")
    if settings["anyio_lazy"] == "on":
        for rel, (_, patched_hash) in ANYIO_LAZY_FILES.items():
            check_source(overlay / rel, patched_hash)
        for mod_name, rel in (("anyio", "anyio/__init__.py"), ("anyio.pytest_plugin", "anyio/pytest_plugin.py")):
            loaded_anyio = sys.modules.get(mod_name)
            if loaded_anyio is not None and Path(loaded_anyio.__file__).resolve(strict=True) != overlay / rel:
                raise RuntimeError(f"pytest loaded {loaded_anyio.__file__}, not the patched {mod_name} overlay")
    elif (overlay / "anyio").exists():
        for rel, (stock_hash, _) in ANYIO_LAZY_FILES.items():
            check_source(overlay / rel, stock_hash)
    cov_control_path = Path(import_module("coverage.control").__file__).resolve(strict=True)
    if cov_control_path != overlay / "coverage" / "control.py":
        raise RuntimeError(f"pytest loaded {cov_control_path}, not the requested coverage.control overlay")
    check_source(cov_control_path, COV_CONTROL_SHA256["lazy_reporters" if settings["cov_lazy_reporters"] == "on" else "stock"])
    for name, (relative, _, hashes) in PYTEST_PATCHES.items():
        expected = overlay / relative
        if expected.exists():
            if relative == "pytest/__main__.py":
                module = import_module("pytest")
                loaded = Path(module.__file__).resolve(strict=True).with_name("__main__.py")
                if not hasattr(session.config, "workerinput"):
                    main = sys.modules.get("__main__")
                    if Path(getattr(main, "__file__", "")).resolve() != expected:
                        raise RuntimeError("Fast controller exit requires the staged python -m pytest entry point")
            else:
                loaded = Path(import_module(relative[:-3].replace("/", ".")).__file__).resolve(strict=True)
            if loaded != expected:
                raise RuntimeError(f"pytest loaded {loaded}, not the requested overlay {expected}")
            check_source(loaded, selected_pytest_hash(name, hashes, settings))
    data_path = Path(import_module("coverage.data").__file__).resolve(strict=True)
    if data_path != overlay / "coverage" / "data.py":
        raise RuntimeError("Coverage combiner did not load from the requested overlay")
    check_source(data_path, DATA_SHA256[settings["cov_bulk_combine"]])
    if settings["win_nt_finalpath"] == "on":
        check_finalpath_loaded(overlay)
    for module_name, location, hashes, variant in (
        ("coverage.core", overlay / "coverage" / "core.py", CORE_SHA256, "sysmon" if settings["cov_sysmon"] == "on" else "stock"),
        ("coverage.sysmon", overlay / "coverage" / "sysmon.py", SYSMON_SHA256, "sysmon" if settings["cov_sysmon"] == "on" else "stock"),
        ("pytest_cov.plugin", overlay / "pytest_cov" / "plugin.py", PLUGIN_SHA256,
         cov_plugin_variant(settings["xdist_early_exit"], settings["xdist_no_dup_cov"], settings["cov_parallel_parse"])),
    ):
        module_path = Path(import_module(module_name).__file__).resolve(strict=True)
        if module_path != location:
            raise RuntimeError(f"pytest loaded {module_path}, not requested overlay {location}")
        check_source(location, hashes[variant])
    plugin = session.config.pluginmanager.getplugin("_cov")
    if plugin is None or plugin.cov_controller is None:
        raise RuntimeError("The coverage variant requires an active pytest-cov controller")
    collector = plugin.cov_controller.cov._collector
    expected_tracer = "SysMonitor" if settings["cov_sysmon"] == "on" else "CTracer"
    tracer_type = getattr(import_module("coverage.sysmon" if settings["cov_sysmon"] == "on" else "coverage.tracer"), expected_tracer)
    if (collector is None or collector.tracer_name() != expected_tracer
            or not collector.tracers or any(type(tracer) is not tracer_type for tracer in collector.tracers)
            or (settings["cov_sysmon"] == "on" and any(not tracer.sysmon_on for tracer in collector.tracers))):
        raise RuntimeError(f"Expected active {expected_tracer} in the pytest coverage collector")
    numbits = Path(sys.modules["coverage.numbits"].__file__).resolve(strict=True)
    if numbits != overlay / "coverage" / "numbits.py":
        raise RuntimeError(f"pytest loaded {numbits}, not the requested overlay in {overlay}")
    check_source(numbits, NUMBITS_SHA256["int_or" if settings["cov_numbits"] == "on" else "stock"])
    data_variant = (VARIANTS[overlay.name][1] + ("+keepopen" if settings["cov_sqlite_keepopen"] == "on" else "")
                    + ("+buffered" if settings["cov_buffered_lines"] == "on" else ""))
    for module_name, hashes, variant in (
        ("sqlitedb", SQLITEDB_SHA256, "keepopen" if settings["cov_sqlite_keepopen"] == "on" else "stock"),
        ("sqldata", SQLDATA_SHA256, data_variant),
        ("collector", COLLECTOR_SHA256, "buffered" if settings["cov_buffered_lines"] == "on" else "stock"),
    ):
        module_path = Path(sys.modules["coverage." + module_name].__file__).resolve(strict=True)
        if module_path != overlay / "coverage" / (module_name + ".py"):
            raise RuntimeError(f"pytest loaded {module_path}, not the requested overlay in {overlay}")
        check_source(module_path, hashes[variant])
    if settings["proactor_wakeup"] != "off":
        proactor = sys.modules.get("_hobl_proactor_lab")
        if proactor is None:
            raise RuntimeError("IOCP startup activation is missing; sitecustomize did not run")
        proactor.record_pytest(session.config)
    files = Path(sys.modules["coverage.files"].__file__).resolve(strict=True)
    if files != overlay / "coverage" / "files.py":
        raise RuntimeError(f"pytest loaded {files}, not the requested overlay in {overlay}")
    if settings["realpath_variant"] != "off":
        experiment = sys.modules.get("coverage._hobl_realpath_lab")
        if experiment is None:
            raise RuntimeError("The requested realpath overlay did not activate")
        experiment.record_pytest(session.config)
    if "on" in (settings["xdist_fast_worker_exit"], settings["xdist_file_dispatch"], settings["cov_parallel_parse"], settings["win_pcore_serial"]):
        remote = Path(import_module("xdist.remote").__file__).resolve(strict=True)
        if remote != overlay / "xdist" / "remote.py":
            raise RuntimeError(f"pytest loaded {remote}, not the requested xdist remote overlay")
        check_source(remote, REMOTE_SHA256[xdist_remote_variant(
            settings["xdist_fast_worker_exit"], settings["xdist_file_dispatch"],
            settings["cov_parallel_parse"], settings["win_pcore_serial"],
        )])
    if hasattr(session.config, "workerinput"):
        check_source(files, FILES_SHA256["winabs" if settings["cov_winabs"] == "on" else "stock"])
        return
    if "on" in (settings["xdist_parallel_start"], settings["xdist_early_exit"], settings["xdist_no_dup_cov"],
                settings["xdist_fast_worker_exit"], settings["xdist_fast_loadgroup"], settings["xdist_file_dispatch"],
                settings["cov_parallel_parse"], settings["win_pcore_serial"]):
        for module_name, hashes, kind in (
            ("workermanage", WORKERMANAGE_SHA256, xdist_manager_variant(settings["xdist_parallel_start"], settings["xdist_early_exit"], settings["xdist_file_dispatch"], settings["cov_parallel_parse"])),
            ("dsession", DSESSION_SHA256, xdist_session_variant(settings["xdist_early_exit"], settings["xdist_no_dup_cov"], settings["xdist_file_dispatch"], settings["cov_parallel_parse"])),
            ("remote", REMOTE_SHA256, xdist_remote_variant(settings["xdist_fast_worker_exit"], settings["xdist_file_dispatch"], settings["cov_parallel_parse"], settings["win_pcore_serial"])),
            ("scheduler.loadscope", LOADSCOPE_SHA256, "fast_loadgroup" if settings["xdist_fast_loadgroup"] == "on" else "stock"),
        ):
            module_path = Path(import_module("xdist." + module_name).__file__).resolve(strict=True)
            expected_path = overlay.joinpath("xdist", *module_name.split(".")).with_suffix(".py")
            if module_path != expected_path:
                raise RuntimeError(f"pytest loaded {module_path}, not the requested xdist overlay")
            check_source(module_path, hashes[kind])
        if settings["xdist_file_dispatch"] == "on":
            helper_path = Path(import_module("xdist._hobl_file_dispatch").__file__).resolve(strict=True)
            if helper_path != overlay / "xdist" / "_hobl_file_dispatch.py":
                raise RuntimeError(f"pytest loaded {helper_path}, not the requested file-dispatch overlay")
            check_source(helper_path, FILE_DISPATCH_HELPER_SHA256)
    module = sys.modules[plugin.cov_controller.summary.__module__]
    engine = Path(module.__file__).resolve(strict=True)
    if engine != overlay / "pytest_cov" / "engine.py":
        raise RuntimeError(f"pytest loaded {engine}, not the requested overlay in {overlay}")
    data_module = sys.modules["coverage.sqldata"]
    sqldata = Path(data_module.__file__).resolve(strict=True)
    if sqldata != overlay / "coverage" / "sqldata.py":
        raise RuntimeError(f"pytest loaded {sqldata}, not the requested overlay in {overlay}")
    parser_path = Path(import_module("coverage.parser").__file__).resolve(strict=True)
    if parser_path != overlay / "coverage" / "parser.py":
        raise RuntimeError(f"pytest loaded {parser_path}, not the requested parser overlay in {overlay}")
    check_source(parser_path, PARSER_SHA256["fast_parser" if settings["cov_fast_parser"] == "on" else "stock"])
    cov_python_path = Path(import_module("coverage.python").__file__).resolve(strict=True)
    if cov_python_path != overlay / "coverage" / "python.py":
        raise RuntimeError(f"pytest loaded {cov_python_path}, not the requested coverage.python overlay in {overlay}")
    check_source(cov_python_path, COV_PYTHON_SHA256["parallel_parse" if settings["cov_parallel_parse"] == "on" else "stock"])
    receipt = identity(overlay, **settings)
    receipt["exec_priority"] = exec_info["exec_priority"]
    receipt["priority_class"] = exec_info["priority_class"]
    receipt["is_foreground_console"] = exec_info["is_foreground_console"]
    receipt["controller_default_cpu_set_count"] = exec_info.get("default_cpu_set_count")
    receipt["exec_priority_controller"] = exec_info
    if settings["realpath_variant"] != "off":
        import marshal
        import ntpath
        receipt["realpath_code_sha256"] = hashlib.sha256(marshal.dumps(ntpath.realpath.__code__, 2)).hexdigest()
    path = overlay / "loaded.json"
    with path.open("x", encoding="utf-8") as stream:
        json.dump(receipt, stream)
    controller = plugin.cov_controller
    controller.summary = timed_report(controller, data_module.CoverageData, receipt, path)


def finalize(overlay, metrics, trials, receipt_path, workers, loop, exit_code, cov_winabs="off", realpath_variant="off",
             proactor_wakeup="off", cov_numbits="off", cov_sqlite_keepopen="off", xdist_parallel_start="off", xdist_early_exit="off",
             cov_buffered_lines="off", xdist_no_dup_cov="off", win_nt_finalpath="off", protobuf_upb="off",
             cov_sysmon="off", xdist_fast_worker_exit="off",
             cov_bulk_combine="off", pytest_no_double_gc="off", pytest_fast_ctrl_exit="off", pytest_parallel_rmrf="off",
             win_fast_platform="off", win_lazy_mimetypes="off",
             win_timeout_watchdog="off", win_venv_symlink="off", anyio_thread_cache="off", collect_stat_cache="off",
             xdist_fast_loadgroup="off", win_direct_git="off", xdist_file_dispatch="off", argon2_neon="off",
             python_dll_build="off", python_dll_build_sha256="", python_dll_build_toolset="",
             socketserver_wakeup="off", xdist_fast_discover="off", cov_fast_parser="off",
             cov_parallel_parse="off", win_pcore_serial="off", sentry_fast_git="off",
             win_direct_stdio="off", inline_snapshot_lazy="off", logfire_lazy="off",
             anyio_lazy="off", cov_lazy_reporters="off", uv_link_mode="default"):
    expected = identity(overlay, cov_winabs, realpath_variant, proactor_wakeup, cov_numbits, cov_sqlite_keepopen,
                        xdist_parallel_start, xdist_early_exit, cov_buffered_lines, xdist_no_dup_cov, win_nt_finalpath, protobuf_upb,
                        cov_sysmon, xdist_fast_worker_exit,
                        cov_bulk_combine, pytest_no_double_gc, pytest_fast_ctrl_exit, pytest_parallel_rmrf,
                        win_fast_platform, win_lazy_mimetypes,
                        win_timeout_watchdog=win_timeout_watchdog, win_venv_symlink=win_venv_symlink,
                        anyio_thread_cache=anyio_thread_cache, collect_stat_cache=collect_stat_cache,
                        xdist_fast_loadgroup=xdist_fast_loadgroup, win_direct_git=win_direct_git,
                        xdist_file_dispatch=xdist_file_dispatch, argon2_neon=argon2_neon,
                        socketserver_wakeup=socketserver_wakeup, xdist_fast_discover=xdist_fast_discover,
                        cov_fast_parser=cov_fast_parser, cov_parallel_parse=cov_parallel_parse,
                        win_pcore_serial=win_pcore_serial, sentry_fast_git=sentry_fast_git,
                        inline_snapshot_lazy=inline_snapshot_lazy, logfire_lazy=logfire_lazy,
                        anyio_lazy=anyio_lazy, cov_lazy_reporters=cov_lazy_reporters)
    path = overlay / "loaded.json"
    if not path.is_file():
        raise ValueError("The pytest controller did not attest the requested coverage variant; see the test log")
    receipt = json.loads(path.read_text(encoding="utf-8"))
    if any(receipt.get(key) != value for key, value in expected.items()):
        raise ValueError("Controller coverage identity does not match the requested overlay")
    receipt.setdefault("exec_priority", (os.environ.get("HOBL_EXEC_PRIORITY") or "off").strip().lower())
    receipt["win_direct_stdio"] = win_direct_stdio
    receipt["uv_link_mode"] = uv_link_mode
    exec_dir = overlay / "exec_priority_receipts"
    if exec_dir.is_dir():
        try:
            worker_exec = {
                p.stem: json.loads(p.read_text(encoding="utf-8"))
                for p in sorted(exec_dir.glob("gw*.json"))
            }
            if worker_exec:
                receipt["worker_priority_classes"] = {
                    role: info.get("priority_class") for role, info in worker_exec.items()
                }
                receipt["worker_is_foreground_console"] = {
                    role: info.get("is_foreground_console") for role, info in worker_exec.items()
                }
                receipt["worker_default_cpu_set_counts"] = {
                    role: info.get("default_cpu_set_count") for role, info in worker_exec.items()
                }
        except (OSError, ValueError):
            pass
    if "on" in (win_fast_platform, win_lazy_mimetypes,
                win_timeout_watchdog, win_venv_symlink, anyio_thread_cache, collect_stat_cache,
                xdist_fast_loadgroup, win_direct_git, xdist_file_dispatch):
        try:
            runtime = json.loads((overlay / "runtime_receipts" / "controller.json").read_text(encoding="utf-8"))
            count = runtime["workers"]
            if not isinstance(count, int) or count < 0:
                raise ValueError("Invalid attested worker count")
            records = {"controller": runtime}
            records.update({path.stem: json.loads(path.read_text(encoding="utf-8")) for path in
                            (overlay / "runtime_receipts").glob("gw*.json")})
            if len(records) - 1 < count:
                raise ValueError("Missing worker runtime receipts")
            for record in records.values():
                if any(record.get(key) != expected[key] for key in ("win_fast_platform", "win_lazy_mimetypes",
                       "win_venv_symlink", "venv_symlink_active", "win_timeout_watchdog", "anyio_thread_cache", "collect_stat_cache",
                       "xdist_fast_loadgroup", "win_direct_git", "xdist_file_dispatch")):
                    raise ValueError("Worker stdlib/runtime receipt mismatch")
                if any(record.get(key) != runtime.get(key) for key in ("win_direct_git_effective", "win_direct_git_direct", "win_direct_git_status")):
                    raise ValueError("Worker direct-Git status mismatch")
                if (record.get("win_direct_git_path") or "").lower() != (runtime.get("win_direct_git_path") or "").lower():
                    raise ValueError("Worker direct-Git resolved path mismatch")
            receipt.update(runtime_workers=len(records) - 1,
                           win_direct_git_effective=runtime["win_direct_git_effective"],
                           win_direct_git_direct=runtime["win_direct_git_direct"],
                           win_direct_git_status=runtime["win_direct_git_status"],
                           win_direct_git_path=runtime["win_direct_git_path"])
        except (OSError, ValueError, KeyError) as error:
            if exit_code == 0:
                raise
            receipt["runtime_verify_error"] = str(error)
    if realpath_variant != "off":
        try:
            realpath = load_helper("hobl_realpath_lab")
            verified = realpath.verify(overlay, realpath_variant, workers, expected["files_sha256"])
            if receipt.get("realpath_code_sha256") != verified["realpath_code_sha256"]:
                raise ValueError("Controller loaded receipt has mismatched realpath code")
            receipt.update(verified)
        except (OSError, ValueError, KeyError, RuntimeError) as error:
            if exit_code == 0:
                raise
            receipt["realpath_verify_error"] = str(error)
    if proactor_wakeup != "off":
        try:
            receipt.update(load_helper("hobl_proactor_lab").verify(overlay, workers))
        except (OSError, ValueError, KeyError, RuntimeError) as error:
            if exit_code == 0:
                raise
            receipt["proactor_verify_error"] = str(error)
    report, bitmap = (receipt.get(key) for key in TIMINGS)
    valid = (all(isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
                 for value in (report, bitmap)) and 0 < bitmap <= report)
    if not valid:
        if exit_code == 0:
            raise ValueError("Missing or invalid coverage report timings; refusing a successful trial")
        for key in TIMINGS:
            receipt[key] = None
        receipt["timing_error"] = "Coverage report did not complete"
    with metrics.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.reader(stream))
    values = dict(rows)
    times = {key: float(values[key]) for key in ("build_time", "test_time", "scenario_runtime")}
    if not all(math.isfinite(value) and value >= 0 for value in times.values()):
        raise ValueError("Invalid benchmark timings")
    receipt.update(times, workers_requested=workers, loop=loop, pytest_exit_code=exit_code,
                   run_id=overlay.parent.name, utc=datetime.now(timezone.utc).isoformat(),
                   python_dll_build=python_dll_build, python_dll_build_sha256=python_dll_build_sha256,
                   python_dll_build_toolset=python_dll_build_toolset)
    encoded = json.dumps(receipt, allow_nan=False)
    receipt_path.write_text(encoded + "\n", encoding="utf-8")
    with trials.open("a", encoding="utf-8", newline="\n") as stream:
        stream.write(encoded + "\n")
    rows = [row for row in rows if row[0] not in TIMINGS]
    rows.extend([key, "" if receipt[key] is None else format(receipt[key], ".9f")] for key in TIMINGS)
    with metrics.open("w", encoding="utf-8", newline="") as stream:
        csv.writer(stream, lineterminator="\n").writerows(rows)
    print(f"Coverage trial: {encoded}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    prep = commands.add_parser("prepare")
    prep.add_argument("overlay", type=Path)
    prep.add_argument("--protobuf-cache", type=Path)
    prep.add_argument("--protobuf-index-url", default=os.environ.get("PIP_INDEX_URL") or "https://packagefeedproxy.microsoft.io/pypi/simple")
    prep.add_argument("--argon2-cache", type=Path)
    prep.add_argument("--argon2-index-url", default=os.environ.get("PIP_INDEX_URL") or "https://packagefeedproxy.microsoft.io/pypi/simple")
    result = commands.add_parser("finalize")
    result.add_argument("overlay", type=Path)
    result.add_argument("--metrics", type=Path, required=True)
    result.add_argument("--trials", type=Path, required=True)
    result.add_argument("--receipt", type=Path, required=True)
    result.add_argument("--workers", required=True)
    result.add_argument("--loop", type=int, required=True)
    result.add_argument("--exit-code", type=int, required=True)
    result.add_argument("--python-dll-build", choices=("off", "clang_pgo", "clang_hybrid_pgo", "clang_hybrid_pgo_ng"), default="off")
    result.add_argument("--python-dll-build-sha256", default="")
    result.add_argument("--python-dll-build-toolset", default="")
    result.add_argument("--win-direct-stdio", choices=("off", "on"), default="off")
    result.add_argument("--uv-link-mode", choices=("default", "hardlink", "clone", "copy"), default="default")
    for command in (prep, result):
        command.add_argument("--cov-winabs", choices=("off", "on"), default="off")
        command.add_argument("--realpath-variant", choices=("off", "stock", "exact"), default="off")
        command.add_argument("--proactor-wakeup", choices=("off", "iocp"), default="off")
        command.add_argument("--cov-numbits", choices=("off", "on"), default="off")
        command.add_argument("--cov-sqlite-keepopen", choices=("off", "on"), default="off")
        command.add_argument("--xdist-parallel-start", choices=("off", "on"), default="off")
        command.add_argument("--xdist-early-exit", choices=("off", "on"), default="off")
        command.add_argument("--cov-buffered-lines", choices=("off", "on"), default="off")
        command.add_argument("--xdist-no-dup-cov", choices=("off", "on"), default="off")
        command.add_argument("--win-nt-finalpath", choices=("off", "on"), default="off")
        command.add_argument("--protobuf-upb", choices=("off", "on"), default="off")
        command.add_argument("--cov-sysmon", choices=("off", "on"), default="off")
        command.add_argument("--xdist-fast-worker-exit", choices=("off", "on"), default="off")
        command.add_argument("--cov-bulk-combine", choices=("off", "on"), default="off")
        command.add_argument("--pytest-no-double-gc", choices=("off", "on"), default="off")
        command.add_argument("--pytest-fast-ctrl-exit", choices=("off", "on"), default="off")
        command.add_argument("--pytest-parallel-rmrf", choices=("off", "on"), default="off")
        command.add_argument("--win-fast-platform", choices=("off", "on"), default="off")
        command.add_argument("--win-lazy-mimetypes", choices=("off", "on"), default="off")
        command.add_argument("--win-timeout-watchdog", choices=("off", "on"), default="off")
        command.add_argument("--win-venv-symlink", choices=("off", "on"), default="off")
        command.add_argument("--anyio-thread-cache", choices=("off", "on"), default="off")
        command.add_argument("--collect-stat-cache", choices=("off", "on"), default="off")
        command.add_argument("--xdist-fast-loadgroup", choices=("off", "on"), default="off")
        command.add_argument("--win-direct-git", choices=("off", "on"), default="off")
        command.add_argument("--xdist-file-dispatch", choices=("off", "on"), default="off")
        command.add_argument("--argon2-neon", choices=("off", "on", "pool"), default="off")
        command.add_argument("--socketserver-wakeup", choices=("off", "on"), default="off")
        command.add_argument("--xdist-fast-discover", choices=("off", "on"), default="off")
        command.add_argument("--cov-fast-parser", choices=("off", "on"), default="off")
        command.add_argument("--cov-parallel-parse", choices=("off", "on"), default="off")
        command.add_argument("--win-pcore-serial", choices=("off", "on"), default="off")
        command.add_argument("--sentry-fast-git", choices=("off", "on"), default="off")
        command.add_argument("--inline-snapshot-lazy", choices=("off", "on"), default="off")
        command.add_argument("--logfire-lazy", choices=("off", "on"), default="off")
        command.add_argument("--anyio-lazy", choices=("off", "on"), default="off")
        command.add_argument("--cov-lazy-reporters", choices=("off", "on"), default="off")
    args = parser.parse_args()
    try:
        if args.action == "prepare":
            prepare(args.overlay.resolve(), args.cov_winabs, args.realpath_variant, args.proactor_wakeup, args.cov_numbits,
                    args.cov_sqlite_keepopen, args.xdist_parallel_start, args.xdist_early_exit, args.cov_buffered_lines,
                    args.xdist_no_dup_cov, args.win_nt_finalpath, args.protobuf_upb, args.protobuf_cache, args.protobuf_index_url,
                    args.cov_sysmon, args.xdist_fast_worker_exit,
                    args.cov_bulk_combine, args.pytest_no_double_gc, args.pytest_fast_ctrl_exit, args.pytest_parallel_rmrf,
                    args.win_fast_platform, args.win_lazy_mimetypes,
                    args.win_timeout_watchdog, args.win_venv_symlink, args.anyio_thread_cache, args.collect_stat_cache,
                    args.xdist_fast_loadgroup, args.win_direct_git, args.xdist_file_dispatch,
                    args.argon2_neon, args.argon2_cache, args.argon2_index_url,
                    args.socketserver_wakeup, args.xdist_fast_discover, args.cov_fast_parser,
                    args.cov_parallel_parse, args.win_pcore_serial, args.sentry_fast_git,
                    args.inline_snapshot_lazy, args.logfire_lazy, args.anyio_lazy, args.cov_lazy_reporters)
        else:
            finalize(args.overlay.resolve(), args.metrics, args.trials, args.receipt,
                     args.workers, args.loop, args.exit_code, args.cov_winabs, args.realpath_variant, args.proactor_wakeup,
                     args.cov_numbits, args.cov_sqlite_keepopen, args.xdist_parallel_start, args.xdist_early_exit,
                     args.cov_buffered_lines, args.xdist_no_dup_cov, args.win_nt_finalpath, args.protobuf_upb,
                     args.cov_sysmon, args.xdist_fast_worker_exit,
                     args.cov_bulk_combine, args.pytest_no_double_gc, args.pytest_fast_ctrl_exit, args.pytest_parallel_rmrf,
                     args.win_fast_platform, args.win_lazy_mimetypes,
                     args.win_timeout_watchdog, args.win_venv_symlink, args.anyio_thread_cache, args.collect_stat_cache,
                     args.xdist_fast_loadgroup, args.win_direct_git, args.xdist_file_dispatch, args.argon2_neon,
                     args.python_dll_build, args.python_dll_build_sha256, args.python_dll_build_toolset,
                     args.socketserver_wakeup, args.xdist_fast_discover, args.cov_fast_parser,
                     args.cov_parallel_parse, args.win_pcore_serial, args.sentry_fast_git,
                     args.win_direct_stdio, args.inline_snapshot_lazy, args.logfire_lazy,
                     args.anyio_lazy, args.cov_lazy_reporters, args.uv_link_mode)
    except (OSError, ValueError, RuntimeError, KeyError, subprocess.SubprocessError) as error:
        sys.exit(f" ERROR - Coverage variant: {error}")
