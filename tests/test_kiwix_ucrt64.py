"""Offline temporary-directory regressions for the UCRT64 Kiwix producer."""

import importlib.util
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import socket
import stat
import subprocess
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock
from urllib.parse import urlparse


TEST_ROOT = Path(tempfile.gettempdir()).resolve()
SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "prepare-kiwix-ucrt64.py"
SPEC = importlib.util.spec_from_file_location("kiwix_ucrt64_tested", SCRIPT)
PRODUCER = importlib.util.module_from_spec(SPEC)
with mock.patch.object(subprocess, "run", side_effect=AssertionError("Import must not run tools")), \
        mock.patch.object(socket, "create_connection", side_effect=AssertionError("Import must remain offline")):
    SPEC.loader.exec_module(PRODUCER)

MASTERS = sorted(PRODUCER.MASTER_FINGERPRINTS)[:3]
DEVELOPER = "A" * 40
SIGNING_SUBKEY = "B" * 40
NOW = 1000


def key_record(fingerprint, kind="pub", validity="-", created=10, expires=0, capabilities="sc"):
    fields = [kind, validity, "4096", "1", fingerprint[-16:], str(created),
              str(expires) if expires else "", "", "", "", "", capabilities]
    return ":".join(fields) + ":\nfpr:::::::::" + fingerprint + ":\n"


def uid_record(value="Synthetic packager", validity="-"):
    return ":".join(["uid", validity, "", "", "", "", "", "", "", value]) + ":\n"


def certification(issuer, validity="!", created=20, expires=0, category="10x", complete_issuer=True):
    fields = ["sig", validity, "", "1", issuer[-16:], str(created),
              str(expires) if expires else "", "", "", "", category, "",
              issuer if complete_issuer else "", "", "", "8"]
    return ":".join(fields) + ":\n"


def developer_listing(certifiers=MASTERS, **key_options):
    return key_record(DEVELOPER, **key_options) + uid_record() + \
        "".join(certification(issuer) for issuer in certifiers)


def master_listing(**first_key_options):
    return key_record(MASTERS[0], **first_key_options) + \
        "".join(key_record(issuer) for issuer in MASTERS[1:])


def signature_status(signing=DEVELOPER, primary=DEVELOPER, signed_at=500, expires=0, digest=10):
    return ("[GNUPG:] NEWSIG\n"
            "[GNUPG:] GOODSIG AAAAAAAAAAAAAAAA Synthetic packager\n"
            f"[GNUPG:] VALIDSIG {signing} 2026-11-10 {signed_at} {expires} 4 0 1 {digest} 00 {primary}\n")


class OfflineTests(unittest.TestCase):
    def setUp(self):
        tool_guard = mock.patch.object(subprocess, "run", side_effect=AssertionError("Real tools are disabled"))
        network_guard = mock.patch.object(socket, "create_connection", side_effect=AssertionError("Network is disabled"))
        tool_guard.start()
        network_guard.start()
        self.addCleanup(tool_guard.stop)
        self.addCleanup(network_guard.stop)


class KeyParsingTests(OfflineTests):
    def test_primary_subkey_and_uid_keep_separate_fingerprints(self):
        text = developer_listing() + key_record(SIGNING_SUBKEY, kind="sub", created=100,
                                                expires=2000, capabilities="s")
        parsed = PRODUCER.parse_keys(text)[DEVELOPER]
        self.assertEqual(parsed["fingerprint"], DEVELOPER)
        self.assertEqual(parsed["created"], 10)
        self.assertEqual(parsed["expires"], 0)
        self.assertEqual(parsed["uids"][0]["value"], "Synthetic packager")
        self.assertEqual(parsed["subkeys"][0]["fingerprint"], SIGNING_SUBKEY)
        self.assertEqual(parsed["subkeys"][0]["expires"], 2000)

    def test_lowercase_fingerprints_are_normalized(self):
        parsed = PRODUCER.parse_keys(key_record(DEVELOPER.lower()))
        self.assertIn(DEVELOPER, parsed)

    def test_fingerprints_are_exactly_40_or_64_hex_characters(self):
        for length in [40, 64]:
            with self.subTest(accepted=length):
                self.assertIn("A" * length, PRODUCER.parse_keys(key_record("A" * length)))
        for fingerprint in ["A" * length for length in [16, 39, 41, 48, 63, 65]] + ["Z" * 40]:
            with self.subTest(rejected=fingerprint):
                with self.assertRaises(ValueError):
                    PRODUCER.parse_keys(key_record(fingerprint))

    def test_missing_duplicate_and_orphan_records_are_rejected(self):
        for text in ["pub:-:4096:1:id:10:::\n", "fpr:::::::::" + DEVELOPER + ":\n",
                     key_record(SIGNING_SUBKEY, kind="sub"), uid_record(),
                     key_record(DEVELOPER) * 2,
                     ":".join(["pub", "-", "4096", "1", "id", "10", "", "", "", "", "", "sc"])]:
            with self.subTest(text=text):
                with self.assertRaises(ValueError):
                    PRODUCER.parse_keys(text)


class KeyLifetimeTests(OfflineTests):
    def live(self, **options):
        return PRODUCER.parse_keys(key_record(DEVELOPER, **options))[DEVELOPER]

    def test_current_key_without_expiry_is_usable(self):
        PRODUCER.require_live_key(self.live(), NOW, set())

    def test_revoked_expired_disabled_and_invalid_states_are_rejected(self):
        for validity in ["r", "e", "d", "i", "n"]:
            with self.subTest(validity=validity):
                with self.assertRaises(ValueError):
                    PRODUCER.require_live_key(self.live(validity=validity), NOW, set())
        with self.assertRaises(ValueError):
            PRODUCER.require_live_key(self.live(capabilities="scD"), NOW, set())
        key = self.live()
        key["revocation_seen"] = True
        with self.assertRaises(ValueError):
            PRODUCER.require_live_key(key, NOW, set())

    def test_explicit_revocation_and_missing_fingerprint_are_rejected(self):
        with self.assertRaises(ValueError):
            PRODUCER.require_live_key(self.live(), NOW, {DEVELOPER})
        key = self.live()
        del key["fingerprint"]
        with self.assertRaises(ValueError):
            PRODUCER.require_live_key(key, NOW, set())

    def test_creation_and_expiry_boundaries_are_checked(self):
        with self.assertRaises(ValueError):
            PRODUCER.require_live_key(self.live(created=NOW + 1), NOW, set())
        with self.assertRaises(ValueError):
            PRODUCER.require_live_key(self.live(expires=NOW), NOW, set())
        PRODUCER.require_live_key(self.live(created=NOW, expires=NOW + 1), NOW, set())


class MasterCertificationTests(OfflineTests):
    def check(self, text=None, masters=None, revoked=None):
        return PRODUCER.require_three_masters(text or developer_listing(), DEVELOPER,
                                             masters or master_listing(), revoked or set(), NOW)

    def test_three_distinct_complete_master_fingerprints_are_accepted(self):
        proof = self.check()
        self.assertEqual(proof["developer"], DEVELOPER)
        self.assertEqual(proof["masters"], sorted(MASTERS))
        self.assertEqual(proof["uid"], "Synthetic packager")

    def test_duplicate_certifications_do_not_increase_the_master_count(self):
        with self.assertRaises(ValueError):
            self.check(developer_listing([MASTERS[0]] * 3))

    def test_short_key_ids_and_unknown_full_fingerprints_do_not_count(self):
        for complete in [False, True]:
            text = key_record(DEVELOPER) + uid_record()
            issuers = MASTERS if not complete else [MASTERS[0], MASTERS[1], "C" * 40]
            text += "".join(certification(issuer, complete_issuer=complete) for issuer in issuers)
            with self.subTest(complete=complete):
                with self.assertRaises(ValueError):
                    self.check(text)

    def test_only_valid_certification_classes_count(self):
        for category in ["10x", "11x", "12x", "13x"]:
            text = key_record(DEVELOPER) + uid_record() + \
                "".join(certification(issuer, category=category) for issuer in MASTERS)
            with self.subTest(accepted=category):
                self.check(text)
        for category in ["18x", "20x", "30x"]:
            text = key_record(DEVELOPER) + uid_record() + \
                "".join(certification(issuer, category=category) for issuer in MASTERS)
            with self.subTest(rejected=category):
                with self.assertRaises(ValueError):
                    self.check(text)
        for validity in ["%", "-", "?", ""]:
            text = key_record(DEVELOPER) + uid_record() + \
                "".join(certification(issuer, validity=validity) for issuer in MASTERS)
            with self.subTest(validity=validity):
                with self.assertRaises(ValueError):
                    self.check(text)

    def test_expired_future_and_precreation_certifications_do_not_count(self):
        for options in [{"expires": NOW}, {"created": NOW + 1}, {"created": 5}]:
            text = key_record(DEVELOPER) + uid_record() + \
                certification(MASTERS[0], **options) + \
                "".join(certification(issuer) for issuer in MASTERS[1:])
            with self.subTest(options=options):
                with self.assertRaises(ValueError):
                    self.check(text)
        with self.assertRaises(ValueError):
            self.check(masters=master_listing(created=100))

    def test_invalid_master_or_developer_is_rejected(self):
        for options in [{"expires": NOW}, {"validity": "r"}, {"capabilities": "scD"}]:
            with self.subTest(options=options):
                with self.assertRaises(ValueError):
                    self.check(masters=master_listing(**options))
        for revoked in [{MASTERS[0]}, {DEVELOPER}]:
            with self.subTest(revoked=revoked):
                with self.assertRaises(ValueError):
                    self.check(revoked=revoked)
        with self.assertRaises(ValueError):
            self.check(key_record(SIGNING_SUBKEY))

    def test_certifications_are_not_unioned_across_uids(self):
        text = key_record(DEVELOPER) + uid_record("first") + \
            "".join(certification(issuer) for issuer in MASTERS[:2]) + \
            uid_record("second") + certification(MASTERS[2])
        with self.assertRaises(ValueError):
            self.check(text)

    def test_revoked_uid_is_rejected_and_a_separate_usable_uid_can_pass(self):
        revoked = key_record(DEVELOPER) + uid_record() + \
            "".join(certification(issuer) for issuer in MASTERS) + "rev:!:::::::::30x:\n"
        with self.assertRaises(ValueError):
            self.check(revoked)
        text = revoked + uid_record("usable") + "".join(certification(issuer) for issuer in MASTERS)
        self.assertEqual(self.check(text)["uid"], "usable")

    def test_subkey_binding_signatures_do_not_count_as_uid_certifications(self):
        text = key_record(DEVELOPER) + uid_record() + key_record(SIGNING_SUBKEY, kind="sub") + \
            "".join(certification(issuer) for issuer in MASTERS)
        with self.assertRaises(ValueError):
            self.check(text)


class SigningKeyTests(OfflineTests):
    def listing(self, **subkey_options):
        return developer_listing() + key_record(SIGNING_SUBKEY, kind="sub", capabilities="s",
                                                **subkey_options)

    def check(self, text=None, signer=SIGNING_SUBKEY, signed_at=500, revoked=None):
        return PRODUCER.require_signing_key(text or self.listing(), DEVELOPER, signer,
                                           signed_at, NOW, revoked or set())

    def test_primary_and_member_signing_subkey_are_accepted(self):
        self.check(signer=DEVELOPER)
        self.check(self.listing(created=100, expires=2000))

    def test_unknown_or_unlisted_signing_key_is_rejected(self):
        with self.assertRaises(ValueError):
            self.check(signer="C" * 40)
        with self.assertRaises(ValueError):
            self.check(key_record("C" * 40))

    def test_future_and_precreation_signature_times_are_rejected(self):
        for signed_at in [5, NOW + 1]:
            with self.subTest(signed_at=signed_at):
                with self.assertRaises(ValueError):
                    self.check(signed_at=signed_at)
        with self.assertRaises(ValueError):
            self.check(self.listing(created=600))

    def test_revoked_expired_and_nonsigning_subkeys_are_rejected(self):
        with self.assertRaises(ValueError):
            self.check(revoked={SIGNING_SUBKEY})
        with self.assertRaises(ValueError):
            self.check(self.listing(expires=NOW))
        with self.assertRaises(ValueError):
            self.check(developer_listing() + key_record(SIGNING_SUBKEY, kind="sub", capabilities="e"))


class SignatureStatusTests(OfflineTests):
    def details(self, status=None):
        with mock.patch.object(PRODUCER.time, "time", return_value=NOW):
            return PRODUCER.signature_details(status if status is not None else signature_status())

    def test_single_complete_validsig_has_exact_metadata(self):
        self.assertEqual(self.details(), {
            "signing_fingerprint": DEVELOPER,
            "primary_fingerprint": DEVELOPER,
            "signed_at": 500,
            "signature_expires": 0,
            "hash_algorithm": 10,
        })

    def test_lowercase_and_64_character_fingerprints_are_accepted(self):
        for fingerprint in [DEVELOPER.lower(), "C" * 64]:
            with self.subTest(fingerprint=fingerprint):
                details = self.details(signature_status(signing=fingerprint, primary=fingerprint))
                self.assertEqual(details["primary_fingerprint"], fingerprint.upper())

    def test_partial_or_nonhex_fingerprints_are_rejected(self):
        for fingerprint in ["A" * length for length in [16, 39, 41, 48, 63, 65]] + ["Z" * 40]:
            for field in ["signing", "primary"]:
                with self.subTest(fingerprint=fingerprint, field=field):
                    with self.assertRaises(ValueError):
                        self.details(signature_status(**{field: fingerprint}))

    def test_missing_multiple_truncated_and_overlong_records_are_rejected(self):
        complete = signature_status()
        valid_line = next(line for line in complete.splitlines() if " VALIDSIG " in line)
        for status in ["[GNUPG:] GOODSIG id name\n", complete + valid_line + "\n",
                       " ".join(valid_line.split()[:-1]), valid_line + " surplus"]:
            with self.subTest(status=status):
                with self.assertRaises(ValueError):
                    self.details(status)

    def test_only_the_approved_sha2_digest_set_is_accepted(self):
        for digest in [8, 9, 10, 11]:
            with self.subTest(accepted=digest):
                self.assertEqual(self.details(signature_status(digest=digest))["hash_algorithm"], digest)
        for digest in [0, 1, 2, 3, 5, 7, 12]:
            with self.subTest(rejected=digest):
                with self.assertRaises(ValueError):
                    self.details(signature_status(digest=digest))

    def test_signature_expiry_boundary_is_enforced(self):
        for expires in [1, NOW]:
            with self.subTest(expired=expires):
                with self.assertRaises(ValueError):
                    self.details(signature_status(expires=expires))
        self.assertEqual(self.details(signature_status(expires=NOW + 1))["signature_expires"], NOW + 1)


def assert_test_path(path):
    resolved = Path(path).resolve()
    if (resolved == TEST_ROOT or not resolved.is_relative_to(TEST_ROOT)
            or not resolved.relative_to(TEST_ROOT).parts[0].startswith(("kiwix-ucrt-unit-", "kiwix-ucrt-files-"))):
        raise AssertionError("Test cleanup path escapes its temporary directory")
    return resolved


class CheckedTemporaryDirectory(tempfile.TemporaryDirectory):
    def cleanup(self):
        if assert_test_path(self.name).parent != TEST_ROOT:
            raise AssertionError("Cleanup requires a direct child of the test temp directory")
        super().cleanup()


class SignatureVerifierTests(OfflineTests):
    def setUp(self):
        super().setUp()
        self.temporary = CheckedTemporaryDirectory(dir=TEST_ROOT, prefix="kiwix-ucrt-unit-")
        self.addCleanup(self.temporary.cleanup)
        self.root = assert_test_path(self.temporary.name)
        (self.root / "git").mkdir()
        for exe in ("gpg.exe", "gpgv.exe", "gpg", "gpgv"):
            (self.root / "git" / exe).touch()
        self.keyring = self.root / "keyring.gpg"
        self.keyring.write_bytes(b"synthetic keyring; tool execution is mocked")
        self.revoked = self.root / "revoked.txt"
        self.revoked.write_text("", encoding="utf-8")
        self.payload = self.root / "artifact.asset"
        self.payload.write_bytes(b"synthetic package")
        self.signature = self.root / "artifact.sig"
        self.signature.write_bytes(b"synthetic detached signature")
        self.commands = []

    def fake_run(self, command, log, **options):
        self.commands.append((command, log, options))
        if "--list-keys" in command:
            return master_listing().encode("utf-8")
        if "--check-sigs" in command:
            return developer_listing().encode("utf-8")
        if "--status-fd" in command:
            return signature_status().encode("utf-8")
        return b""

    def verifier(self):
        return PRODUCER.SignatureVerifier(self.root / "verification", self.root / "git" / "gpg.exe",
                                          self.keyring, self.revoked)

    def test_posix_preflight_verifier_is_used(self):
        gpg, gpgv = PRODUCER.validate_gpg_tools(self.root / "git/gpg")
        with mock.patch.object(PRODUCER, "run", side_effect=self.fake_run), mock.patch.object(PRODUCER.time, "time", return_value=NOW):
            verifier = PRODUCER.SignatureVerifier(self.root / "verification", gpg, self.keyring, self.revoked)
            verifier.verify(self.payload, self.signature, "posix")
        self.assertIn(gpgv, [cmd[0] for cmd, _, _ in self.commands])

    def test_verification_uses_relative_artifacts_and_caches_certification(self):
        with mock.patch.object(PRODUCER, "run", side_effect=self.fake_run), \
                mock.patch.object(PRODUCER.time, "time", return_value=NOW):
            verifier = self.verifier()
            first = verifier.verify(self.payload, self.signature, "first")
            second = verifier.verify(self.payload, self.signature, "second")
        self.assertEqual(first["primary_fingerprint"], DEVELOPER)
        self.assertEqual(second["master_certification"]["masters"], sorted(MASTERS))
        checks = [command for command, _, _ in self.commands if "--check-sigs" in command]
        self.assertEqual(len(checks), 1)
        for command, _, options in self.commands:
            self.assertEqual(options["cwd"], self.root / "verification")
            if "--status-fd" in command:
                self.assertFalse(Path(command[-1]).is_absolute())
                self.assertNotIn("\\", command[-1])
                self.assertTrue(command[-2].startswith("./"))
        self.assertEqual(self.payload.read_bytes(), b"synthetic package")

    def test_explicit_revoked_primary_cannot_verify(self):
        self.revoked.write_text(DEVELOPER + "\n", encoding="utf-8")
        with mock.patch.object(PRODUCER, "run", side_effect=self.fake_run), \
                mock.patch.object(PRODUCER.time, "time", return_value=NOW):
            verifier = self.verifier()
            with self.assertRaises(ValueError):
                verifier.verify(self.payload, self.signature, "revoked")

    def test_tool_failure_propagates_without_changing_payload(self):
        def failing_run(command, log, **options):
            if "--status-fd" in command:
                raise RuntimeError("synthetic gpgv failure")
            return self.fake_run(command, log, **options)

        with mock.patch.object(PRODUCER, "run", side_effect=failing_run):
            verifier = self.verifier()
            with self.assertRaisesRegex(RuntimeError, "synthetic gpgv failure"):
                verifier.verify(self.payload, self.signature, "failure")
        self.assertEqual(self.payload.read_bytes(), b"synthetic package")

    def test_unsafe_label_is_rejected_before_copying_signature(self):
        outside = self.root / "outside.sig"
        outside.write_bytes(b"preserve outside verification directory")
        with mock.patch.object(PRODUCER, "run", side_effect=self.fake_run), \
                mock.patch.object(PRODUCER.time, "time", return_value=NOW):
            verifier = self.verifier()
            with self.assertRaises(ValueError):
                verifier.verify(self.payload, self.signature, "../outside")
        self.assertEqual(outside.read_bytes(), b"preserve outside verification directory")


class CFixtureTests(OfflineTests):
    def setUp(self):
        super().setUp()
        self.temporary = CheckedTemporaryDirectory(dir=TEST_ROOT, prefix="kiwix-ucrt-files-")
        self.addCleanup(self.temporary.cleanup)
        self.root = assert_test_path(self.temporary.name)

    def write(self, relative, content=b"fixture"):
        path = assert_test_path(self.root / relative)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return path

    def write_json(self, relative, value):
        return self.write(relative, (json.dumps(value) + "\n").encode("utf-8"))


class MetadataFieldsTests(OfflineTests):
    def test_repeated_values_keep_original_order(self):
        fields = PRODUCER.fields_from_metadata(
            "# source metadata = excluded\npkgname = sample\ndepend = first\n"
            "depend = second\n\n  depend = third  \nignored\n")
        self.assertEqual(fields, {"pkgname": ["sample"], "depend": ["first", "second", "third"]})

    def test_only_first_delimiter_splits_the_value(self):
        fields = PRODUCER.fields_from_metadata("description = answer = 42\nkey = \n")
        self.assertEqual(fields["description"], ["answer = 42"])
        self.assertEqual(fields["key"], [""])


class PackagePayloadTests(OfflineTests):
    def test_fixed_zero_byte_cc_libs_metadata_package_has_no_payload(self):
        package = {"name": "mingw-w64-ucrt-x86_64-cc-libs", "installed_bytes": 0}
        names = [".PKGINFO", ".BUILDINFO", ".MTREE"]
        self.assertEqual(PRODUCER.package_payload(package, names), [])

    def test_empty_payload_exception_does_not_cover_other_names(self):
        for name in ["mingw-w64-ucrt-x86_64-libgcc", "mingw-w64-ucrt-x86_64-cc-libs-extra", "cc-libs"]:
            with self.subTest(name=name):
                with self.assertRaisesRegex(ValueError, "fixed zero-byte cc-libs"):
                    PRODUCER.package_payload({"name": name, "installed_bytes": 0}, [".PKGINFO", ".BUILDINFO"])

    def test_cc_libs_without_exact_zero_installed_bytes_cannot_skip_payload(self):
        for package in [{"name": "mingw-w64-ucrt-x86_64-cc-libs"},
                        {"name": "mingw-w64-ucrt-x86_64-cc-libs", "installed_bytes": 1},
                        {"name": "mingw-w64-ucrt-x86_64-cc-libs", "installed_bytes": "0"}]:
            with self.subTest(package=package):
                with self.assertRaisesRegex(ValueError, "fixed zero-byte cc-libs"):
                    PRODUCER.package_payload(package, [".PKGINFO", ".BUILDINFO", ".MTREE"])

    def test_install_script_prevents_empty_metadata_package_exception(self):
        package = {"name": "mingw-w64-ucrt-x86_64-cc-libs", "installed_bytes": 0}
        with self.assertRaisesRegex(ValueError, "fixed zero-byte cc-libs"):
            PRODUCER.package_payload(package, [".PKGINFO", ".BUILDINFO", ".INSTALL"])

    def test_normal_ucrt_payload_returns_files_without_directories_or_metadata(self):
        package = {"name": "mingw-w64-ucrt-x86_64-libgcc", "installed_bytes": 42}
        names = [".PKGINFO", ".BUILDINFO", ".MTREE", ".INSTALL", "ucrt64/", "ucrt64/bin/",
                 "ucrt64/bin/libgcc_s_seh-1.dll", "ucrt64/share/licenses/libgcc/COPYING"]
        self.assertEqual(PRODUCER.package_payload(package, names),
                         ["ucrt64/bin/libgcc_s_seh-1.dll", "ucrt64/share/licenses/libgcc/COPYING"])

    def test_foreign_or_unknown_payload_roots_are_rejected(self):
        package = {"name": "mingw-w64-ucrt-x86_64-libgcc", "installed_bytes": 42}
        for unexpected in ["usr/bin/tool.exe", "mingw64/bin/libgcc.dll", "clang64/bin/tool.exe",
                           "unknown.txt", "unknown/", ".UNKNOWN"]:
            with self.subTest(unexpected=unexpected):
                with self.assertRaisesRegex(ValueError, "unexpected payload path"):
                    PRODUCER.package_payload(package, [".PKGINFO", "ucrt64/bin/libgcc.dll", unexpected])


class InputPlanTests(CFixtureTests):
    def plan(self):
        return {
            "schema": 1,
            "status": "metadata-plan",
            "packages": [{"name": "mingw-w64-ucrt-x86_64-sample", "version": "1.0-1",
                          "url": "https://repo.msys2.org/mingw/ucrt64/sample.pkg.tar.zst",
                          "bytes": 3, "sha256": "1" * 64}],
            "upstream_sources": [{"id": "upstream-sample", "url": "https://example.org/source.tar.gz",
                                  "bytes": 5, "sha256": "2" * 64}],
            "historical_xapian": {"name": "mingw-w64-ucrt-x86_64-xapian-core", "version": "1~1.4.29-2"},
            "meson_subproject_audit": {},
        }

    def validate(self, value):
        return PRODUCER.validated_inputs(self.write_json("inputs.json", value))

    def test_fixed_ucrt_plan_is_returned_unchanged(self):
        value = self.plan()
        self.assertEqual(self.validate(value), value)

    def test_unrecognized_schema_or_status_is_rejected(self):
        for field, value in [("schema", 2), ("status", "acquired")]:
            plan = self.plan()
            plan[field] = value
            with self.subTest(field=field):
                with self.assertRaises(ValueError):
                    self.validate(plan)

    def test_non_ucrt_packages_and_duplicate_names_are_rejected(self):
        for name in ["bash", "mingw-w64-x86_64-sample", "mingw-w64-clang-x86_64-sample"]:
            plan = self.plan()
            plan["packages"][0]["name"] = name
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    self.validate(plan)
        plan = self.plan()
        plan["packages"].append(dict(plan["packages"][0], version="another-version"))
        with self.assertRaises(ValueError):
            self.validate(plan)

    def test_bad_sha_is_rejected_for_packages_and_upstream_sources(self):
        for group in ["packages", "upstream_sources"]:
            for sha256 in ["", "a" * 63, "a" * 65, "A" * 64, "z" * 64, None, 12]:
                plan = self.plan()
                plan[group][0]["sha256"] = sha256
                with self.subTest(group=group, sha256=sha256):
                    with self.assertRaises((ValueError, TypeError)):
                        self.validate(plan)

    def test_lengths_must_be_positive_integers(self):
        for size in [0, -1, True, 1.5, "3", None]:
            plan = self.plan()
            plan["packages"][0]["bytes"] = size
            with self.subTest(size=size):
                with self.assertRaises(ValueError):
                    self.validate(plan)

    def test_http_sources_are_rejected(self):
        for group in ["packages", "upstream_sources"]:
            plan = self.plan()
            plan[group][0]["url"] = "http://example.org/insecure.asset"
            with self.subTest(group=group):
                with self.assertRaises(ValueError):
                    self.validate(plan)

    def test_changed_xapian_versions_are_rejected(self):
        for version in ["1~2.1.0-1", "1~1.4.29-1"]:
            plan = self.plan()
            plan["historical_xapian"]["version"] = version
            with self.subTest(version=version):
                with self.assertRaises(ValueError):
                    self.validate(plan)

    def test_current_and_historical_xapian_cannot_both_enter_prefix(self):
        plan = self.plan()
        plan["packages"][0]["name"] = plan["historical_xapian"]["name"]
        with self.assertRaises(ValueError):
            self.validate(plan)

    def test_historical_xapian_name_cannot_escape_or_change_identity(self):
        for name in ["../outside", "..\\outside", "mingw-w64-ucrt-x86_64-another-package"]:
            plan = self.plan()
            plan["historical_xapian"]["name"] = name
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    self.validate(plan)


class SmallFileBuilder:
    @staticmethod
    def digest(path):
        return hashlib.sha256(assert_test_path(path).read_bytes()).hexdigest()


class ExtractionPublicationTests(CFixtureTests):
    def setUp(self):
        super().setUp()
        self.builder = SmallFileBuilder()
        self.candidate = self.root / "candidate"
        self.candidate.mkdir()
        self.write("candidate/a.txt", b"alpha")
        self.write("candidate/sub/c.txt", b"gamma")
        self.target = self.root / "published"
        self.receipt = self.root / "extraction.json"
        self.pending = self.receipt.with_suffix(".json.pending")
        self.identity = "3" * 64

    def publish(self, **options):
        return PRODUCER.publish_extraction(self.candidate, self.target, self.receipt,
                                            self.identity, self.builder, **options)

    def existing(self, identity=None):
        return PRODUCER.existing_tree(self.target, self.receipt,
                                     identity or self.identity, self.builder)

    def test_tree_records_are_sorted_and_include_empty_files(self):
        self.write("candidate/empty.bin", b"")
        records = PRODUCER.tree_record(self.candidate, self.builder)
        self.assertEqual([item["path"] for item in records], ["a.txt", "empty.bin", "sub/c.txt"])
        self.assertEqual(records[1]["bytes"], 0)
        self.assertEqual(records[1]["sha256"], hashlib.sha256(b"").hexdigest())

    def test_empty_trees_are_rejected(self):
        empty = self.root / "empty"
        empty.mkdir()
        with self.assertRaises(ValueError):
            PRODUCER.tree_record(empty, self.builder)

    def test_reparse_points_are_rejected_before_hashing(self):
        victim = self.candidate / "a.txt"
        original = Path.lstat

        def flagged(path, *args, **kwargs):
            if path == victim:
                return SimpleNamespace(st_mode=stat.S_IFREG, st_file_attributes=0x400, st_size=5)
            return original(path, *args, **kwargs)

        with mock.patch.object(Path, "lstat", new=flagged):
            with self.assertRaisesRegex(ValueError, "reparse point"):
                PRODUCER.tree_record(self.candidate, self.builder)

    def test_directory_rename_precedes_final_receipt_commit(self):
        original = Path.replace
        phases = []

        def observed(path, target):
            if path == self.candidate:
                self.assertTrue(self.pending.is_file())
                self.assertFalse(self.receipt.exists())
                self.assertEqual(json.loads(self.pending.read_text(encoding="utf-8"))["identity"], self.identity)
                phases.append("directory")
            if path == self.pending and Path(target) == self.receipt:
                self.assertTrue(self.target.is_dir())
                self.assertFalse(self.candidate.exists())
                phases.append("receipt")
            return original(path, target)

        with mock.patch.object(Path, "replace", new=observed):
            result = self.publish(extra={"owners": {"a.txt": ["sample"]}})
        self.assertEqual(phases, ["directory", "receipt"])
        self.assertEqual(result["owners"], {"a.txt": ["sample"]})
        self.assertFalse(self.pending.exists())
        self.assertEqual(self.existing(), result)

    def test_pending_receipt_recovers_after_directory_publication(self):
        original = Path.replace

        def fail_commit(path, target):
            if path == self.pending and Path(target) == self.receipt:
                raise OSError("synthetic receipt commit failure")
            return original(path, target)

        with mock.patch.object(Path, "replace", new=fail_commit):
            with self.assertRaisesRegex(OSError, "receipt commit failure"):
                self.publish()
        self.assertTrue(self.target.is_dir())
        self.assertTrue(self.pending.is_file())
        self.assertFalse(self.receipt.exists())
        recovered = self.existing()
        self.assertEqual(recovered["identity"], self.identity)
        self.assertTrue(self.receipt.is_file())
        self.assertFalse(self.pending.exists())

    def test_failed_directory_rename_preserves_candidate_and_pending(self):
        original = Path.replace

        def fail_directory(path, target):
            if path == self.candidate:
                raise OSError("synthetic directory failure")
            return original(path, target)

        with mock.patch.object(Path, "replace", new=fail_directory):
            with self.assertRaisesRegex(OSError, "directory failure"):
                self.publish()
        self.assertTrue(self.candidate.is_dir())
        self.assertTrue(self.pending.is_file())
        self.assertFalse(self.target.exists())
        self.assertFalse(self.receipt.exists())

    def test_pending_wrong_identity_and_changed_contents_are_preserved(self):
        value = {"identity": self.identity, "files": PRODUCER.tree_record(self.candidate, self.builder)}
        self.candidate.replace(self.target)
        self.write_json("extraction.json.pending", value)
        before = self.pending.read_bytes()
        with self.assertRaises(ValueError):
            self.existing(identity="4" * 64)
        self.assertEqual(self.pending.read_bytes(), before)
        self.write("published/a.txt", b"ALPHA")
        with self.assertRaises(ValueError):
            self.existing()
        self.assertFalse(self.receipt.exists())
        self.assertEqual(self.pending.read_bytes(), before)

    def test_committed_tree_rejects_identity_changes_and_content_tampering(self):
        self.publish()
        receipt_before = self.receipt.read_bytes()
        with self.assertRaises(ValueError):
            self.existing(identity="4" * 64)
        self.write("published/a.txt", b"ALPHA")
        with self.assertRaises(ValueError):
            self.existing()
        self.assertEqual(self.receipt.read_bytes(), receipt_before)

    def test_committed_tree_rejects_unrecorded_extra_files(self):
        self.publish()
        self.write("published/user-added.txt", b"preserve this")
        with self.assertRaises(ValueError):
            self.existing()
        self.assertEqual((self.target / "user-added.txt").read_bytes(), b"preserve this")

    def test_unowned_target_is_rejected_without_overwriting(self):
        self.write("published/existing.txt", b"user content")
        with self.assertRaises(ValueError):
            self.existing()
        with self.assertRaises(ValueError):
            self.publish()
        self.assertEqual((self.target / "existing.txt").read_bytes(), b"user content")
        self.assertTrue(self.candidate.is_dir())
        self.assertFalse(self.receipt.exists())

    def test_existing_receipt_prevents_publication_overwrite(self):
        before = b"unrecognized existing receipt"
        self.write("extraction.json", before)
        with self.assertRaises(ValueError):
            self.publish()
        self.assertEqual(self.receipt.read_bytes(), before)
        self.assertTrue(self.candidate.is_dir())
        self.assertFalse(self.target.exists())

    def test_receipt_without_its_target_is_rejected(self):
        self.write_json("extraction.json", {"identity": self.identity, "files": []})
        with self.assertRaises(ValueError):
            self.existing()

    def test_candidate_must_be_direct_child_of_receipt_directory(self):
        boundary = self.root / "staging"
        boundary.mkdir()
        with self.assertRaisesRegex(ValueError, "publication paths"):
            PRODUCER.publish_extraction(self.candidate, boundary / "target", boundary / "receipt.json",
                                         self.identity, self.builder)
        self.assertTrue(self.candidate.is_dir())
        self.assertFalse((boundary / "target").exists())
        self.assertFalse((boundary / "receipt.json.pending").exists())

    def test_target_must_remain_below_receipt_directory(self):
        boundary = self.root / "staging"
        candidate = boundary / "candidate"
        self.write("staging/candidate/content.txt", b"preserve candidate")
        outside = self.root / "outside-target"
        with self.assertRaisesRegex(ValueError, "publication paths"):
            PRODUCER.publish_extraction(candidate, outside, boundary / "receipt.json",
                                         self.identity, self.builder)
        self.assertEqual((candidate / "content.txt").read_bytes(), b"preserve candidate")
        self.assertFalse(outside.exists())

    def test_candidate_and_target_must_differ(self):
        with self.assertRaisesRegex(ValueError, "publication paths"):
            PRODUCER.publish_extraction(self.candidate, self.candidate, self.receipt,
                                         self.identity, self.builder)
        self.assertTrue((self.candidate / "a.txt").is_file())
        self.assertFalse(self.receipt.exists())

    def test_nested_target_is_allowed_with_direct_child_candidate(self):
        self.target = self.root / "sources" / "libzim"
        result = self.publish()
        self.assertEqual(self.existing(), result)
        self.assertTrue((self.target / "sub" / "c.txt").is_file())


class RepositoryMetadataTests(CFixtureTests):
    def package(self, name="sample"):
        return {"name": "mingw-w64-ucrt-x86_64-" + name, "version": "1.0-1",
                "sha256": "5" * 64, "bytes": 3,
                "url": "https://repo.msys2.org/mingw/ucrt64/" + name + ".pkg.tar.zst"}

    def description(self, package, changes=None):
        fields = {"FILENAME": urlparse(package["url"]).path.rsplit("/", 1)[-1],
                  "NAME": package["name"], "VERSION": package["version"],
                  "SHA256SUM": package["sha256"], "CSIZE": str(package["bytes"])}
        fields.update(changes or {})
        return "".join("%" + key + "%\n" + value + "\n\n" for key, value in fields.items()
                       if value is not None)

    def verify(self, packages, descriptions):
        with mock.patch.object(PRODUCER, "run", return_value=descriptions.encode("utf-8")) as run:
            PRODUCER.verify_repository_packages(self.root / "tar.exe", self.root / "database.asset",
                                                {"packages": packages}, self.root)
        self.assertEqual(run.call_args.args[0][-2:], ["--include", "*/desc"])

    def test_all_locked_packages_match_the_signed_repository(self):
        packages = [self.package("first"), self.package("second")]
        extra = self.package("unselected")
        self.verify(packages, "".join(self.description(package) for package in [*packages, extra]))

    def test_changed_version_sha_length_or_filename_is_rejected(self):
        package = self.package()
        changes = [{"VERSION": "2.0-1"}, {"SHA256SUM": "6" * 64},
                   {"CSIZE": "4"}, {"FILENAME": "different.pkg.tar.zst"}]
        for change in changes:
            with self.subTest(change=change):
                with self.assertRaises(ValueError):
                    self.verify([package], self.description(package, change))

    def test_missing_package_or_required_field_is_rejected(self):
        package = self.package()
        for field in ["NAME", "VERSION", "SHA256SUM", "CSIZE"]:
            with self.subTest(field=field):
                with self.assertRaises(ValueError):
                    self.verify([package], self.description(package, {field: None}))
        with self.assertRaises(ValueError):
            self.verify([package], "")
        with self.assertRaises(ValueError):
            self.verify([package, self.package("missing")], self.description(package))

    def test_duplicate_field_values_are_rejected(self):
        package = self.package()
        with self.assertRaises(ValueError):
            self.verify([package], self.description(package, {"SHA256SUM": package["sha256"] + "\n" + "6" * 64}))


class SubprojectAuditTests(CFixtureTests):
    def setUp(self):
        super().setUp()
        self.builder = PRODUCER.builder_module()
        self.sources = {name: self.root / "sources" / name for name in ["libzim", "libkiwix", "kiwix-tools"]}
        for name in self.sources:
            self.write("sources/" + name + "/meson.build", b"project('synthetic', 'cpp')\n")
        wrap = b"[wrap-file]\nsource_url = https://example.invalid/unused-source.tar.gz\n"
        self.wrap = self.write("sources/libzim/subprojects/example.wrap", wrap)
        self.plan = {"meson_subproject_audit": {"meson_build_files": 3, "wraps": [
            {"project": "libzim", "file": "subprojects/example.wrap", "bytes": len(wrap),
             "sha256": hashlib.sha256(wrap).hexdigest()}]}}

    def audit(self):
        return PRODUCER.audit_subprojects(self.sources, self.plan, self.root, self.builder)

    def test_three_toy_projects_and_fixed_wrap_are_recorded_without_tools(self):
        self.audit()
        report = json.loads((self.root / "meson-subproject-audit.json").read_text(encoding="utf-8"))
        self.assertEqual(report, self.plan["meson_subproject_audit"])

    def test_changed_meson_file_count_is_rejected(self):
        self.write("sources/libzim/nested/meson.build", b"# additional nested build file\n")
        with self.assertRaisesRegex(ValueError, "Meson subproject audit"):
            self.audit()
        self.assertFalse((self.root / "meson-subproject-audit.json").exists())

    def test_explicit_subproject_call_is_rejected_even_with_matching_file_count(self):
        self.write("sources/libkiwix/meson.build", b"project('synthetic', 'cpp')\nsubproject \n ('hidden')\n")
        with self.assertRaisesRegex(ValueError, "Meson subproject audit"):
            self.audit()

    def test_wrap_content_tampering_and_wrong_hash_are_rejected(self):
        original = self.wrap.read_bytes()
        self.wrap.write_bytes(b"X" + original[1:])
        with self.assertRaisesRegex(ValueError, "wrap differs"):
            self.audit()
        self.wrap.write_bytes(original)
        self.plan["meson_subproject_audit"]["wraps"][0]["sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "wrap differs"):
            self.audit()

    def test_missing_wrap_and_wrong_size_are_rejected(self):
        item = self.plan["meson_subproject_audit"]["wraps"][0]
        item["bytes"] += 1
        with self.assertRaisesRegex(ValueError, "wrap differs"):
            self.audit()
        item["file"] = "subprojects/missing.wrap"
        with self.assertRaisesRegex(ValueError, "wrap differs"):
            self.audit()


class WorkspaceBudgetTests(CFixtureTests):
    def setUp(self):
        super().setUp()
        self.staging = self.root / "staging"
        self.destination = self.root / "destination"
        self.staging.mkdir()
        self.destination.mkdir()
        self.plan = {"packages": [{"installed_bytes": 128}], "runtime_sources": [{"bytes": 32}],
                     "declared_download_bytes": 64}

    def budget(self):
        return PRODUCER.workspace_budget(self.plan, self.staging, self.destination)

    def test_empty_workspaces_forecast_below_eight_gib(self):
        record = self.budget()
        self.assertEqual(record["existing_workspace_bytes"], 0)
        self.assertEqual(record["forecast_peak_bytes"], 2 * 1024 ** 3 + 352)
        self.assertLess(record["forecast_peak_bytes"], record["limit_bytes"])
        self.assertEqual(json.loads((self.staging / "workspace-budget.json").read_text(encoding="utf-8")), record)

    def test_declared_installed_size_triggers_limit_without_large_files(self):
        self.plan["packages"][0]["installed_bytes"] = 4 * 1024 ** 3
        with self.assertRaisesRegex(ValueError, "8 GiB"):
            self.budget()
        report = json.loads((self.staging / "workspace-budget.json").read_text(encoding="utf-8"))
        self.assertGreater(report["forecast_peak_bytes"], report["limit_bytes"])
        self.assertEqual(report["existing_workspace_bytes"], 0)

    def test_existing_logical_bytes_trigger_limit_without_allocating_payload(self):
        victim = self.write("destination/one-byte.bin", b"x")
        original = Path.lstat

        def logical_size(path, *args, **kwargs):
            if path == victim:
                return SimpleNamespace(st_mode=stat.S_IFREG, st_file_attributes=0, st_size=8 * 1024 ** 3)
            return original(path, *args, **kwargs)

        with mock.patch.object(Path, "lstat", new=logical_size):
            with self.assertRaisesRegex(ValueError, "8 GiB"):
                self.budget()
        self.assertEqual(victim.stat().st_size, 1)
        report = json.loads((self.staging / "workspace-budget.json").read_text(encoding="utf-8"))
        self.assertEqual(report["existing_workspace_bytes"], 8 * 1024 ** 3)

    def test_existing_small_files_in_both_roots_are_counted(self):
        self.write("staging/old.log", b"abc")
        self.write("destination/sub/old.bin", b"12345")
        self.assertEqual(self.budget()["existing_workspace_bytes"], 8)

    def test_reparse_and_symbolic_entries_are_rejected(self):
        victim = self.write("staging/entry.txt", b"x")
        original = Path.lstat
        for mode, attributes in [(stat.S_IFREG, 0x400), (stat.S_IFLNK, 0)]:
            def flagged(path, *args, **kwargs):
                if path == victim:
                    return SimpleNamespace(st_mode=mode, st_file_attributes=attributes, st_size=1)
                return original(path, *args, **kwargs)

            with self.subTest(mode=mode, attributes=attributes), mock.patch.object(Path, "lstat", new=flagged):
                with self.assertRaisesRegex(ValueError, "reparse point"):
                    self.budget()
        self.assertFalse((self.staging / "workspace-budget.json").exists())

    def test_older_attempt_bytes_are_included_with_the_current_attempt(self):
        workspace = self.root / "maker-workspace"
        active = workspace / "attempt-current"
        self.write("maker-workspace/attempt-old/preserved.partial", b"old data")
        self.write("maker-workspace/attempt-current/active.log", b"new")
        self.write("destination/data.bin", b"output")
        with mock.patch.object(PRODUCER, "STAGING_ROOT", workspace):
            record = PRODUCER.workspace_budget(self.plan, active, self.destination)
        self.assertEqual(record["workspace_root"], str(workspace))
        self.assertEqual(record["existing_workspace_bytes"], 17)
        self.assertTrue((active / "workspace-budget.json").is_file())

    def test_preserved_older_attempt_can_exhaust_budget_without_allocating_large_file(self):
        workspace = self.root / "maker-workspace"
        active = workspace / "attempt-current"
        active.mkdir(parents=True)
        victim = self.write("maker-workspace/attempt-old/preserved.partial", b"x")
        original = Path.lstat

        def logical_size(path, *args, **kwargs):
            if path == victim:
                return SimpleNamespace(st_mode=stat.S_IFREG, st_file_attributes=0, st_size=8 * 1024 ** 3)
            return original(path, *args, **kwargs)

        with mock.patch.object(PRODUCER, "STAGING_ROOT", workspace), \
                mock.patch.object(Path, "lstat", new=logical_size):
            with self.assertRaisesRegex(ValueError, "8 GiB"):
                PRODUCER.workspace_budget(self.plan, active, self.destination)
        self.assertEqual(victim.stat().st_size, 1)
        report = json.loads((active / "workspace-budget.json").read_text(encoding="utf-8"))
        self.assertEqual(report["existing_workspace_bytes"], 8 * 1024 ** 3)

    def test_reparse_entry_in_older_attempt_is_not_ignored(self):
        workspace = self.root / "maker-workspace"
        active = workspace / "attempt-current"
        active.mkdir(parents=True)
        victim = self.write("maker-workspace/attempt-old/entry.txt", b"x")
        original = Path.lstat

        def flagged(path, *args, **kwargs):
            if path == victim:
                return SimpleNamespace(st_mode=stat.S_IFREG, st_file_attributes=0x400, st_size=1)
            return original(path, *args, **kwargs)

        with mock.patch.object(PRODUCER, "STAGING_ROOT", workspace), mock.patch.object(Path, "lstat", new=flagged):
            with self.assertRaisesRegex(ValueError, "reparse point"):
                PRODUCER.workspace_budget(self.plan, active, self.destination)
        self.assertFalse((active / "workspace-budget.json").exists())


class DefaultCppStandardTests(OfflineTests):
    def test_lf_macro_output_reports_default_standard(self):
        macros = "#define __GNUC__ 16\n#define __cplusplus 202002L\n#define __GXX_ABI_VERSION 1020\n"
        self.assertEqual(PRODUCER.default_cpp_standard(macros), 202002)

    def test_crlf_macro_output_reports_default_standard(self):
        macros = "#define __GNUC__ 16\r\n#define __cplusplus 202002L\r\n#define __GXX_ABI_VERSION 1020\r\n"
        self.assertEqual(PRODUCER.default_cpp_standard(macros), 202002)

    def test_missing_cpp_macro_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "default C\\+\\+ standard"):
            PRODUCER.default_cpp_standard("#define __GNUC__ 16\r\n")


class CompilerStandardSummaryTests(OfflineTests):
    def test_quoted_windows_command_preserves_standard_flag(self):
        command = '"C:\\Native Tools\\g++.exe" "-IC:\\installed libraries\\include" "-std=c++17" -c "source file.cpp"'
        self.assertEqual(PRODUCER.compiler_standards([{"command": command}]), ["c++17"])

    def test_unquoted_commands_deduplicate_their_standard_flags(self):
        entries = [{"command": "g++.exe -std=c++11 -c first.cpp"},
                   {"command": "g++.exe -std=c++11 -c second.cpp"}]
        self.assertEqual(PRODUCER.compiler_standards(entries), ["c++11"])

    def test_argument_lists_take_precedence_over_command_text(self):
        entry = {"arguments": ["g++.exe", "-std=c++20", "-c", "source.cpp"],
                 "command": "g++.exe -std=c++98 -c source.cpp"}
        self.assertEqual(PRODUCER.compiler_standards([entry]), ["c++20"])


LIBKIWIX_SOURCE_ROOT = "libkiwix-30adab733771835f25697e4f2ea18dc2eec4e92d"
LIBKIWIX_SOURCE_SHA256 = "f281b613e869d5c9ca8fa165a456d4ad3c92bce8478505888471a3552c50bac9"
KNOWN_LIBKIWIX_LINKS = {
    "test/data/corner_cases/c#": "c#.html",
    "test/data/corner_cases/c_sharp.html": "c#.html",
    "test/data/zimfile&other.zim": "zimfile.zim",
    "test/data/zimfile_raycharles.zim": "zimfile.zim",
    "test/data/zimfile_raycharles_uncategorized.zim": "zimfile.zim",
}


def allowed_source_links():
    return [{"path": LIBKIWIX_SOURCE_ROOT + "/" + path, "target": target, "type": "2"}
            for path, target in KNOWN_LIBKIWIX_LINKS.items()]


def allowed_source_item(cache_path=None):
    item = {"id": "libkiwix-14.2.0", "sha256": LIBKIWIX_SOURCE_SHA256}
    if cache_path is not None:
        item["cache_path"] = str(cache_path)
    return item


class CheckedSourceLinkTests(OfflineTests):
    def test_exact_five_reviewed_symbolic_links_are_excluded(self):
        self.assertEqual(PRODUCER.LIBKIWIX_TEST_LINKS, KNOWN_LIBKIWIX_LINKS)
        links = allowed_source_links()
        exclusions = PRODUCER.checked_source_links(allowed_source_item(), links)
        self.assertEqual(len(exclusions), 5)
        self.assertEqual([(entry["archive_path"], entry["link_target"]) for entry in exclusions],
                         [(entry["path"], entry["target"]) for entry in links])
        self.assertTrue(all("unbuilt test fixture" in entry["reason"] for entry in exclusions))

    def test_no_links_require_no_exclusion_exception(self):
        self.assertEqual(PRODUCER.checked_source_links({}, []), [])

    def test_other_source_identity_hash_or_archive_root_is_rejected(self):
        for changed in [{"id": "libkiwix-14.1.1"}, {"sha256": "0" * 64}]:
            item = dict(allowed_source_item(), **changed)
            with self.subTest(changed=changed):
                with self.assertRaises(ValueError):
                    PRODUCER.checked_source_links(item, allowed_source_links())
        links = allowed_source_links()
        links[0]["path"] = links[0]["path"].replace(LIBKIWIX_SOURCE_ROOT, "libkiwix-" + "0" * 40)
        with self.assertRaises(ValueError):
            PRODUCER.checked_source_links(allowed_source_item(), links)

    def test_unknown_link_and_changed_target_are_rejected(self):
        links = allowed_source_links()
        links.append({"path": LIBKIWIX_SOURCE_ROOT + "/src/unknown-link", "target": "file.cpp", "type": "2"})
        with self.assertRaises(ValueError):
            PRODUCER.checked_source_links(allowed_source_item(), links)
        links = allowed_source_links()
        links[0]["target"] = "another.html"
        with self.assertRaises(ValueError):
            PRODUCER.checked_source_links(allowed_source_item(), links)

    def test_missing_or_duplicate_reviewed_links_are_rejected(self):
        links = allowed_source_links()
        with self.assertRaises(ValueError):
            PRODUCER.checked_source_links(allowed_source_item(), links[:-1])
        with self.assertRaises(ValueError):
            PRODUCER.checked_source_links(allowed_source_item(), [*links, dict(links[0])])

    def test_known_fixed_archive_cannot_lose_all_five_reviewed_links(self):
        with self.assertRaises(ValueError):
            PRODUCER.checked_source_links(allowed_source_item(), [])

    def test_hard_link_type_cannot_use_the_symbolic_link_exception(self):
        links = allowed_source_links()
        links[0]["type"] = "1"
        with self.assertRaises(ValueError):
            PRODUCER.checked_source_links(allowed_source_item(), links)

    def test_absolute_and_tree_escape_targets_are_rejected(self):
        for target in ["/outside.html", "C:\\outside.html", "C:/outside.html", "../../../../../outside.html"]:
            links = allowed_source_links()
            links[0]["target"] = target
            with self.subTest(target=target):
                with self.assertRaises(ValueError):
                    PRODUCER.checked_source_links(allowed_source_item(), links)

    def test_absolute_or_parent_relative_link_paths_are_rejected(self):
        for path in ["/" + LIBKIWIX_SOURCE_ROOT + "/test/data/corner_cases/c#",
                     "../" + LIBKIWIX_SOURCE_ROOT + "/test/data/corner_cases/c#"]:
            links = allowed_source_links()
            links[0]["path"] = path
            with self.subTest(path=path):
                with self.assertRaises(ValueError):
                    PRODUCER.checked_source_links(allowed_source_item(), links)


class SourceLinkArchiveTests(CFixtureTests):
    def archive(self, links=(), special=None):
        archive_path = self.root / "source.tar.gz"
        with tarfile.open(archive_path, "w:gz") as archive:
            regular = tarfile.TarInfo(LIBKIWIX_SOURCE_ROOT + "/README")
            regular.size = 7
            archive.addfile(regular, io.BytesIO(b"fixture"))
            for link in links:
                entry = tarfile.TarInfo(link["path"])
                entry.type = link["type"].encode("ascii")
                entry.linkname = link["target"]
                archive.addfile(entry)
            if special is not None:
                entry = tarfile.TarInfo(LIBKIWIX_SOURCE_ROOT + "/special")
                entry.type = special
                archive.addfile(entry)
        return archive_path

    def test_tar_headers_return_exact_reviewed_exclusions_without_extraction(self):
        archive = self.archive(allowed_source_links())
        exclusions = PRODUCER.source_link_exclusions(allowed_source_item(archive))
        self.assertEqual(len(exclusions), 5)
        self.assertEqual(sorted(entry["archive_path"] for entry in exclusions),
                         sorted(entry["path"] for entry in allowed_source_links()))
        self.assertFalse((self.root / LIBKIWIX_SOURCE_ROOT).exists())

    def test_ordinary_source_tar_with_no_links_needs_no_exception(self):
        archive = self.archive()
        self.assertEqual(PRODUCER.source_link_exclusions({"id": "other-source", "cache_path": str(archive)}), [])

    def test_tar_hard_link_headers_are_rejected(self):
        links = allowed_source_links()
        links[0]["type"] = "1"
        archive = self.archive(links)
        with self.assertRaises(ValueError):
            PRODUCER.source_link_exclusions(allowed_source_item(archive))

    def test_special_tar_entries_are_rejected(self):
        archive = self.archive(special=tarfile.FIFOTYPE)
        with self.assertRaisesRegex(ValueError, "unsupported special file"):
            PRODUCER.source_link_exclusions(allowed_source_item(archive))


class ResourceCopyPatchTests(CFixtureTests):
    def setUp(self):
        super().setUp()
        self.patch_text = PRODUCER.RESOURCE_COPY_PATCH.read_text(encoding="utf-8")
        expected = "ebf282ee3ebd58a80a56e41264bd2519229393973a3ad64e433c233b124716d0"
        self.assertEqual(hashlib.sha256(PRODUCER.RESOURCE_COPY_PATCH.read_bytes()).hexdigest(), expected)
        self.assertEqual(PRODUCER.RESOURCE_COPY_PATCH_SHA256, expected)

    def resource_branch(self, platform):
        hunk = self.patch_text.split("@@ -93,7 +94,10 @@", 1)[1].splitlines()[1:]
        new_lines = [line[1:] for line in hunk if line.startswith((" ", "+"))]
        first = new_lines.index("    if preprocessed_content is None:")
        function = "def resource_branch(preprocessed_content, srcpath, outpath):\n" + \
            "\n".join(new_lines[first:]) + "\n"
        copy = mock.Mock()
        symlink = mock.Mock()
        namespace = {"os": SimpleNamespace(name=platform), "shutil": SimpleNamespace(copyfile=copy),
                     "symlink_resource": symlink}
        exec(compile(function, "<reviewed-resource-copy-branch>", "exec"), namespace)
        return namespace["resource_branch"], copy, symlink

    def test_patch_changes_only_import_and_the_original_binary_branch(self):
        additions = [line[1:] for line in self.patch_text.splitlines()
                     if line.startswith("+") and not line.startswith("+++")]
        removals = [line[1:] for line in self.patch_text.splitlines()
                    if line.startswith("-") and not line.startswith("---")]
        self.assertEqual(additions, ["import shutil", "        if os.name == 'nt':",
                                     "            shutil.copyfile(srcpath, outpath)", "        else:",
                                     "            symlink_resource(srcpath, outpath)"])
        self.assertEqual(removals, ["        symlink_resource(srcpath, outpath)"])
        self.assertIn("     preprocessed_content = get_preprocessed_resource(srcpath)", self.patch_text)
        self.assertIn("             print(preprocessed_content, end='', file=target)", self.patch_text)

    def test_windows_binary_branch_copies_without_symlink(self):
        branch, copy, symlink = self.resource_branch("nt")
        branch(None, "source.bin", "output.bin")
        copy.assert_called_once_with("source.bin", "output.bin")
        symlink.assert_not_called()

    def test_unix_binary_branch_keeps_original_symlink(self):
        branch, copy, symlink = self.resource_branch("posix")
        branch(None, "source.bin", "output.bin")
        symlink.assert_called_once_with("source.bin", "output.bin")
        copy.assert_not_called()

    def test_preprocessed_text_branch_remains_identical_on_both_platforms(self):
        for platform in ["nt", "posix"]:
            branch, copy, symlink = self.resource_branch(platform)
            output = self.root / (platform + ".txt")
            branch("already substituted cache-id", "unused-source.txt", output)
            self.assertEqual(output.read_bytes(), b"already substituted cache-id")
            copy.assert_not_called()
            symlink.assert_not_called()


class ResourceCopyVerificationTests(CFixtureTests):
    def setUp(self):
        super().setUp()
        self.source = self.root / "source"
        self.build = self.root / "build"
        self.builder = PRODUCER.builder_module()
        self.binary = b"\xff\x00PNG\x80"
        self.write("source/static/resources_list.txt", b"binary.dat\nplain.txt\npreprocessed.js\n")
        self.write("source/static/binary.dat", self.binary)
        self.write("build/static/binary.dat", self.binary)
        self.write("source/static/plain.txt", b"fixed plain resource")
        self.write("build/static/plain.txt", b"fixed plain resource")
        self.write("source/static/preprocessed.js", b"load('KIWIXCACHEID');")

    def verify(self):
        return PRODUCER.verify_resource_copies(self.source, self.build, self.root, self.builder)

    def test_copied_file_hashes_match_and_preprocessed_text_is_separate(self):
        record = self.verify()
        self.assertEqual(record["validation"], "passed")
        self.assertEqual(record["copy_branch"], "shutil.copyfile")
        self.assertEqual(record["text_preprocessing_resources"], ["preprocessed.js"])
        self.assertEqual([item["path"] for item in record["copied_resources"]], ["binary.dat", "plain.txt"])
        self.assertEqual(record["copied_resources"][0]["sha256"], hashlib.sha256(self.binary).hexdigest())
        self.assertEqual(record["copied_resources"][0]["bytes"], len(self.binary))
        self.assertEqual(json.loads((self.root / "resource-copy-byte-verification.json").read_text(encoding="utf-8")), record)

    def test_same_size_or_different_size_copy_mismatch_is_rejected(self):
        for contents in [b"X" + self.binary[1:], b"different length"]:
            self.write("build/static/binary.dat", contents)
            with self.subTest(contents=contents):
                with self.assertRaisesRegex(ValueError, "copied resource differs"):
                    self.verify()
        self.assertFalse((self.root / "resource-copy-byte-verification.json").exists())


class ResourceProbeExpectationTests(CFixtureTests):
    def setUp(self):
        super().setUp()
        self.build = self.root / "build"
        self.builder = PRODUCER.builder_module()

    def expectation(self, relative, payload):
        self.write("build/static/" + relative, payload)
        cacheid = hashlib.sha1(payload).hexdigest()[:8]
        url = "/" + relative + "?cacheid=" + cacheid
        records = PRODUCER.resource_probe_expectations({url: cacheid}, self.build, self.builder)
        return records[url], cacheid

    def test_text_cacheid_uses_raw_crlf_but_embedded_digest_uses_lf(self):
        payload = b"body {\r\n  color: red;\r\n}\r\n"
        record, cacheid = self.expectation("skin/index.css", payload)
        embedded = payload.replace(b"\r\n", b"\n")
        self.assertEqual(record["preprocessed_sha1"], hashlib.sha1(payload).hexdigest())
        self.assertEqual(record["cacheid"], cacheid)
        self.assertNotEqual(cacheid, hashlib.sha1(embedded).hexdigest()[:8])
        self.assertEqual(record["embedded_sha256"], hashlib.sha256(embedded).hexdigest())
        self.assertEqual(record["embedded_bytes"], len(embedded))

    def test_png_crlf_bytes_remain_part_of_the_embedded_binary(self):
        payload = b"\x89PNG\r\n\x1a\nsynthetic\x00\r\nimage"
        record, cacheid = self.expectation("skin/favicon/favicon-32x32.png", payload)
        self.assertEqual(record["cacheid"], cacheid)
        self.assertEqual(record["embedded_sha256"], hashlib.sha256(payload).hexdigest())
        self.assertEqual(record["embedded_bytes"], len(payload))
        self.assertNotEqual(record["embedded_sha256"], hashlib.sha256(payload.replace(b"\r\n", b"\n")).hexdigest())

    def test_incorrect_cacheid_is_rejected_before_response_expectation(self):
        payload = b"const answer = 42;\r\n"
        self.write("build/static/skin/index.js", payload)
        wrong = "0" * 8
        self.assertNotEqual(hashlib.sha1(payload).hexdigest()[:8], wrong)
        with self.assertRaisesRegex(ValueError, "cacheid differs"):
            PRODUCER.resource_probe_expectations({"/skin/index.js?cacheid=" + wrong: wrong}, self.build, self.builder)

    def test_resource_url_cannot_escape_the_static_directory(self):
        payload = b"private fixture outside static directory"
        self.write("build/private.txt", payload)
        cacheid = hashlib.sha1(payload).hexdigest()[:8]
        for path in ["/../private.txt", "/skin/../../private.txt"]:
            with self.subTest(path=path), self.assertRaises(ValueError):
                PRODUCER.resource_probe_expectations({path + "?cacheid=" + cacheid: cacheid}, self.build, self.builder)


class PathCounterPatchTests(OfflineTests):
    def test_fixed_patch_only_removes_the_two_unused_counter_lines(self):
        expected = "da4b43307c83d25d709c883e92a998578f40caf24b9de935c7338e246f25355e"
        patch_bytes = PRODUCER.PATH_COUNTER_PATCH.read_bytes()
        self.assertEqual(hashlib.sha256(patch_bytes).hexdigest(), expected)
        self.assertEqual(PRODUCER.PATH_COUNTER_PATCH_SHA256, expected)
        lines = patch_bytes.decode("utf-8").splitlines()
        additions = [line[1:] for line in lines if line.startswith("+") and not line.startswith("+++")]
        removals = [line[1:] for line in lines if line.startswith("-") and not line.startswith("---")]
        self.assertEqual(additions, [])
        self.assertEqual(removals, ["  size_t index = 0;", "    index++;"])
        self.assertEqual([line for line in lines if line.startswith("diff --git")],
                         ["diff --git a/src/tools/pathTools.cpp b/src/tools/pathTools.cpp"])

    def test_fixed_network_patch_only_removes_the_unused_loop_counter(self):
        expected = "6ab1df73d141bd6225945640c9ab77f859e2d66e554e802281b4f5627b50ca9c"
        patch_bytes = PRODUCER.NETWORK_COUNTER_PATCH.read_bytes()
        self.assertEqual(hashlib.sha256(patch_bytes).hexdigest(), expected)
        self.assertEqual(PRODUCER.NETWORK_COUNTER_PATCH_SHA256, expected)
        lines = patch_bytes.decode("utf-8").splitlines()
        additions = [line[1:] for line in lines if line.startswith("+") and not line.startswith("+++")]
        removals = [line[1:] for line in lines if line.startswith("-") and not line.startswith("---")]
        self.assertEqual(additions, ["                for (; pUnicast != NULL; ){"])
        self.assertEqual(removals, ["    unsigned int i = 0;", "                for (i = 0; pUnicast != NULL; i++){"])
        self.assertEqual([line for line in lines if line.startswith("diff --git")],
                         ["diff --git a/src/tools/networkTools.cpp b/src/tools/networkTools.cpp"])

    def test_fixed_winsock_patch_only_adds_the_windows_link_library(self):
        expected = "411012b7056fd84be333b49116ce403de944f994ad8329cc53647adac9eb3b63"
        patch_bytes = PRODUCER.WINSOCK_LINK_PATCH.read_bytes()
        self.assertEqual(hashlib.sha256(patch_bytes).hexdigest(), expected)
        self.assertEqual(PRODUCER.WINSOCK_LINK_PATCH_SHA256, expected)
        lines = patch_bytes.decode("utf-8").splitlines()
        additions = [line[1:] for line in lines if line.startswith("+") and not line.startswith("+++")]
        removals = [line[1:] for line in lines if line.startswith("-") and not line.startswith("---")]
        self.assertEqual(additions, ["  extra_libs += ['-liphlpapi', '-lws2_32']"])
        self.assertEqual(removals, ["  extra_libs += ['-liphlpapi']"])
        self.assertIn(" if host_machine.system() == 'windows'", lines)
        self.assertEqual([line for line in lines if line.startswith("diff --git")],
                         ["diff --git a/meson.build b/meson.build"])


class ApprovedSourceFixtureBuilder:
    """Map fixed-source guards onto tiny fixtures while using immutable real copies."""

    original_script = b"# synthetic original resource generator\n"
    patched_script = original_script + b"# synthetic Windows resource-copy patch\n"
    original_cpp = (b"void normalizeParts() {\n  size_t index = 0;\n  for (auto& part: parts) {\n"
                    b"    index++;\n    retain_path_handling(part);\n  }\n}\n")
    patched_cpp = original_cpp.replace(b"  size_t index = 0;\n", b"").replace(b"    index++;\n", b"")
    original_network = (b"void getNetworkInterfacesWin() {\n    unsigned int i = 0;\n"
                        b"                for (i = 0; pUnicast != NULL; i++){\n"
                        b"                  consume(pUnicast);\n                  pUnicast = pUnicast->Next;\n"
                        b"                }\n}\n")
    patched_network = original_network.replace(b"    unsigned int i = 0;\n", b"").replace(
        b"                for (i = 0; pUnicast != NULL; i++){\n", b"                for (; pUnicast != NULL; ){\n")
    original_meson = (b"if host_machine.system() == 'windows'\n"
                      b"  extra_libs += ['-liphlpapi']\nendif\n"
                      b"library('kiwix', link_args: extra_libs)\n"
                      b"pkgconfig.generate(libraries_private: extra_libs)\n")
    patched_meson = original_meson.replace(b"  extra_libs += ['-liphlpapi']\n",
                                             b"  extra_libs += ['-liphlpapi', '-lws2_32']\n")

    def __init__(self):
        self.real = PRODUCER.builder_module()
        self.copy_calls = []

    def digest(self, path):
        path = Path(path)
        if path not in {PRODUCER.RESOURCE_COPY_PATCH, PRODUCER.PATH_COUNTER_PATCH,
                        PRODUCER.NETWORK_COUNTER_PATCH, PRODUCER.WINSOCK_LINK_PATCH}:
            assert_test_path(path)
        data = path.read_bytes()
        if path.name == "kiwix-resources" and data == self.original_script:
            return "ecd2faf60c67f558b8a4eaffc1720c4887269e2b3ae444044d64d7d8188a79db"
        if path.name == "pathTools.cpp" and data == self.original_cpp:
            return "e37bb33214ce6a5ace93e4e751eb2649ec02c3d3cb70ae174dfe883e1cfd1fba"
        if path.name == "networkTools.cpp" and data == self.original_network:
            return "18d04afd052e59224cdcb47d0823ac4ef3dbe4250857724ce36328b2e393c96e"
        if path.name == "meson.build" and data == self.original_meson:
            return "3c50e6e81d01d9a72dd436132d1a157eef4fddc8e3f223859478313df9ccc109"
        return hashlib.sha256(data).hexdigest()

    def atomic_copy(self, source, destination, sha256, size):
        assert_test_path(source)
        assert_test_path(destination)
        self.copy_calls.append((Path(source), Path(destination), sha256, size))
        # Space reservation is unrelated to these byte-sized fixtures. Copy immutability stays real.
        with mock.patch.object(self.real, "check_space"):
            self.real.atomic_copy(source, destination, sha256, size)


class PathCounterSourceMigrationTests(CFixtureTests):
    def setUp(self):
        super().setUp()
        self.builder = ApprovedSourceFixtureBuilder()
        self.original = self.root / "upstream"
        self.write("upstream/scripts/kiwix-resources", self.builder.original_script)
        self.write("upstream/src/tools/pathTools.cpp", self.builder.original_cpp)
        self.write("upstream/src/tools/networkTools.cpp", self.builder.original_network)
        self.write("upstream/meson.build", self.builder.original_meson)
        self.write("upstream/README", b"unchanged upstream fixture")
        self.staging = self.root / "staging"
        self.staging.mkdir()
        self.target = self.staging / "sources" / "libkiwix-windows"
        self.receipt = self.staging / "libkiwix-windows-source.json"
        self.pending = self.receipt.with_suffix(".json.counter-pending")
        self.replacement = self.staging / "pathTools.cpp.approved-patch.pending"
        self.network_replacement = self.staging / "networkTools.cpp.approved-patch.pending"
        self.meson_replacement = self.staging / "meson.build.approved-patch.pending"
        self.item = {"id": "libkiwix-14.2.0", "sha256": LIBKIWIX_SOURCE_SHA256}
        self.resource_identity = hashlib.sha256(
            (self.item["sha256"] + PRODUCER.RESOURCE_COPY_PATCH_SHA256).encode()).hexdigest()
        self.counter_identity = hashlib.sha256((self.item["sha256"] + PRODUCER.RESOURCE_COPY_PATCH_SHA256 +
                                               PRODUCER.PATH_COUNTER_PATCH_SHA256).encode()).hexdigest()
        self.network_identity = hashlib.sha256((self.item["sha256"] + PRODUCER.RESOURCE_COPY_PATCH_SHA256 +
                                                PRODUCER.PATH_COUNTER_PATCH_SHA256 +
                                                PRODUCER.NETWORK_COUNTER_PATCH_SHA256).encode()).hexdigest()
        self.identity = hashlib.sha256((self.item["sha256"] + PRODUCER.RESOURCE_COPY_PATCH_SHA256 +
                                        PRODUCER.PATH_COUNTER_PATCH_SHA256 + PRODUCER.NETWORK_COUNTER_PATCH_SHA256 +
                                        PRODUCER.WINSOCK_LINK_PATCH_SHA256).encode()).hexdigest()
        self.git_calls = []

    def fake_git(self, command, log, **options):
        candidate = assert_test_path(command[2])
        self.assertEqual(candidate.parent, self.staging)
        self.assertNotEqual(candidate, self.target)
        self.assertEqual(command[1], "-C")
        self.assertEqual(command[3], "apply")
        patch = Path(command[-1])
        self.git_calls.append(command)
        if patch == PRODUCER.RESOURCE_COPY_PATCH:
            path = candidate / "scripts" / "kiwix-resources"
            self.assertEqual(path.read_bytes(), self.builder.original_script)
            if "--check" not in command:
                path.write_bytes(self.builder.patched_script)
        elif patch == PRODUCER.PATH_COUNTER_PATCH:
            path = candidate / "src" / "tools" / "pathTools.cpp"
            self.assertEqual(path.read_bytes(), self.builder.original_cpp)
            if "--check" not in command:
                path.write_bytes(self.builder.patched_cpp)
        elif patch == PRODUCER.NETWORK_COUNTER_PATCH:
            path = candidate / "src" / "tools" / "networkTools.cpp"
            self.assertEqual(path.read_bytes(), self.builder.original_network)
            if "--check" not in command:
                path.write_bytes(self.builder.patched_network)
        elif patch == PRODUCER.WINSOCK_LINK_PATCH:
            path = candidate / "meson.build"
            self.assertEqual(path.read_bytes(), self.builder.original_meson)
            if "--check" not in command:
                path.write_bytes(self.builder.patched_meson)
        else:
            self.fail("Unexpected patch entered the source fixture")
        return b""

    def prepare(self, git_side_effect=None):
        with mock.patch.object(PRODUCER, "prepare_source", return_value=self.original), \
                mock.patch.object(PRODUCER, "run", side_effect=git_side_effect or self.fake_git):
            return PRODUCER.prepare_libkiwix(self.root / "tar.exe", self.item, self.staging,
                                             self.builder, self.root / "git.exe")

    def resource_only_tree(self):
        self.target.parent.mkdir()
        shutil.copytree(self.original, self.target)
        (self.target / "scripts" / "kiwix-resources").write_bytes(self.builder.patched_script)
        value = {"identity": self.resource_identity, "files": PRODUCER.tree_record(self.target, self.builder)}
        PRODUCER.write_json(self.receipt, value)
        return self.receipt.read_bytes()

    def test_original_resource_generator_hash_is_bound_before_patch(self):
        (self.original / "scripts" / "kiwix-resources").write_bytes(b"unreviewed resource generator")
        with self.assertRaisesRegex(ValueError, "resource generator differs"):
            self.prepare()
        self.assertEqual(self.git_calls, [])
        self.assertFalse(self.target.exists())

    def test_original_path_source_hash_is_bound_before_counter_patch(self):
        (self.original / "src" / "tools" / "pathTools.cpp").write_bytes(b"unreviewed normalization source")
        with self.assertRaisesRegex(ValueError, "path normalization source differs"):
            self.prepare()
        self.assertEqual(len(self.git_calls), 2)
        self.assertFalse(self.target.exists())

    def test_fresh_source_preparation_records_all_four_fixed_patches(self):
        self.assertEqual(self.prepare(), self.target)
        self.assertEqual((self.target / "src" / "tools" / "pathTools.cpp").read_bytes(), self.builder.patched_cpp)
        self.assertEqual((self.target / "scripts" / "kiwix-resources").read_bytes(), self.builder.patched_script)
        value = json.loads(self.receipt.read_text(encoding="utf-8"))
        self.assertEqual(value["identity"], self.identity)
        self.assertEqual(value["patch_order"], [PRODUCER.RESOURCE_COPY_PATCH.name, PRODUCER.PATH_COUNTER_PATCH.name,
                                                PRODUCER.NETWORK_COUNTER_PATCH.name, PRODUCER.WINSOCK_LINK_PATCH.name])
        self.assertEqual(value["counter_patch"]["source_before_sha256"],
                         "e37bb33214ce6a5ace93e4e751eb2649ec02c3d3cb70ae174dfe883e1cfd1fba")
        self.assertEqual(value["counter_patch"]["source_after_sha256"], hashlib.sha256(self.builder.patched_cpp).hexdigest())
        self.assertEqual(value["network_counter_patch"]["source_before_sha256"],
                         "18d04afd052e59224cdcb47d0823ac4ef3dbe4250857724ce36328b2e393c96e")
        self.assertEqual(value["network_counter_patch"]["source_after_sha256"],
                         hashlib.sha256(self.builder.patched_network).hexdigest())
        self.assertEqual(value["winsock_link_patch"]["source_before_sha256"],
                         "3c50e6e81d01d9a72dd436132d1a157eef4fddc8e3f223859478313df9ccc109")
        self.assertEqual(value["winsock_link_patch"]["source_after_sha256"],
                         hashlib.sha256(self.builder.patched_meson).hexdigest())
        self.assertIn(b"pUnicast = pUnicast->Next;", (self.target / "src" / "tools" / "networkTools.cpp").read_bytes())

    def test_resource_only_source_upgrades_with_real_immutable_copy_and_preserves_receipt(self):
        original_receipt = self.resource_only_tree()
        original_readme = (self.target / "README").read_bytes()
        original_script = (self.target / "scripts" / "kiwix-resources").read_bytes()
        self.assertEqual(self.prepare(), self.target)
        self.assertEqual(len(self.builder.copy_calls), 3)
        self.assertEqual(self.builder.copy_calls[0][1], self.replacement)
        self.assertEqual(self.builder.copy_calls[1][1], self.network_replacement)
        self.assertEqual(self.builder.copy_calls[2][1], self.meson_replacement)
        self.assertEqual((self.target / "src" / "tools" / "pathTools.cpp").read_bytes(), self.builder.patched_cpp)
        self.assertEqual((self.target / "README").read_bytes(), original_readme)
        self.assertEqual((self.target / "scripts" / "kiwix-resources").read_bytes(), original_script)
        self.assertEqual((self.staging / "libkiwix-resourcecopy-only-source.json").read_bytes(), original_receipt)
        self.assertEqual(json.loads(self.receipt.read_text(encoding="utf-8"))["identity"], self.identity)
        self.assertFalse(self.pending.exists())
        self.assertFalse(self.replacement.exists())
        self.assertFalse(self.network_replacement.exists())
        self.assertFalse(self.meson_replacement.exists())

    def test_pending_receipt_recovers_after_source_replacement(self):
        original_receipt = self.resource_only_tree()
        original_replace = Path.replace

        def fail_receipt(path, target):
            if path == self.pending and Path(target) == self.receipt:
                raise OSError("synthetic source receipt commit failure")
            return original_replace(path, target)

        with mock.patch.object(Path, "replace", new=fail_receipt):
            with self.assertRaisesRegex(OSError, "source receipt commit failure"):
                self.prepare()
        self.assertEqual(self.receipt.read_bytes(), original_receipt)
        self.assertTrue(self.pending.is_file())
        self.assertEqual((self.target / "src" / "tools" / "pathTools.cpp").read_bytes(), self.builder.patched_cpp)
        self.assertEqual((self.target / "src" / "tools" / "networkTools.cpp").read_bytes(), self.builder.patched_network)
        self.assertEqual(self.prepare(git_side_effect=AssertionError("Recovery must not reapply patches")), self.target)
        self.assertFalse(self.pending.exists())
        self.assertEqual(json.loads(self.receipt.read_text(encoding="utf-8"))["identity"], self.identity)

    def test_pending_replacement_outside_source_tree_allows_retry_after_rename_failure(self):
        original_receipt = self.resource_only_tree()
        original_replace = Path.replace

        def fail_source_replace(path, target):
            if path == self.replacement:
                raise OSError("synthetic source replacement failure")
            return original_replace(path, target)

        with mock.patch.object(Path, "replace", new=fail_source_replace):
            with self.assertRaisesRegex(OSError, "source replacement failure"):
                self.prepare()
        self.assertEqual(self.receipt.read_bytes(), original_receipt)
        self.assertEqual((self.target / "src" / "tools" / "pathTools.cpp").read_bytes(), self.builder.original_cpp)
        self.assertTrue(self.pending.is_file())
        self.assertTrue(self.replacement.is_file())
        self.assertEqual(self.prepare(), self.target)
        self.assertFalse(self.pending.exists())
        self.assertFalse(self.replacement.exists())

    def test_original_network_source_hash_is_bound_before_third_patch(self):
        (self.original / "src" / "tools" / "networkTools.cpp").write_bytes(b"unreviewed Windows network source")
        with self.assertRaisesRegex(ValueError, "Windows network source differs"):
            self.prepare()
        self.assertEqual(len(self.git_calls), 4)
        self.assertFalse(self.target.exists())

    def test_resource_and_path_receipt_upgrade_changes_only_network_and_meson_sources(self):
        self.resource_only_tree()
        cpp = self.target / "src" / "tools" / "pathTools.cpp"
        cpp.write_bytes(self.builder.patched_cpp)
        PRODUCER.write_json(self.receipt, {"identity": self.counter_identity,
                                           "files": PRODUCER.tree_record(self.target, self.builder)})
        previous = self.receipt.read_bytes()
        self.assertEqual(self.prepare(), self.target)
        self.assertEqual([item[1] for item in self.builder.copy_calls], [self.network_replacement, self.meson_replacement])
        self.assertEqual(cpp.read_bytes(), self.builder.patched_cpp)
        self.assertEqual((self.target / "src" / "tools" / "networkTools.cpp").read_bytes(), self.builder.patched_network)
        self.assertEqual((self.staging / "libkiwix-resourcecopy-and-path-counter-source.json").read_bytes(), previous)

    def test_partial_three_file_upgrade_recovers_without_rolling_back_first_file(self):
        previous = self.resource_only_tree()
        original_replace = Path.replace

        def fail_network_replace(path, target):
            if path == self.network_replacement:
                raise OSError("synthetic second-source replacement failure")
            return original_replace(path, target)

        with mock.patch.object(Path, "replace", new=fail_network_replace):
            with self.assertRaisesRegex(OSError, "second-source replacement failure"):
                self.prepare()
        self.assertEqual(self.receipt.read_bytes(), previous)
        self.assertEqual((self.target / "src" / "tools" / "pathTools.cpp").read_bytes(), self.builder.patched_cpp)
        self.assertEqual((self.target / "src" / "tools" / "networkTools.cpp").read_bytes(), self.builder.original_network)
        self.builder.copy_calls.clear()
        self.assertEqual(self.prepare(), self.target)
        self.assertEqual([item[1] for item in self.builder.copy_calls], [self.network_replacement, self.meson_replacement])
        self.assertEqual((self.target / "src" / "tools" / "pathTools.cpp").read_bytes(), self.builder.patched_cpp)
        self.assertEqual((self.target / "src" / "tools" / "networkTools.cpp").read_bytes(), self.builder.patched_network)
        self.assertEqual((self.target / "meson.build").read_bytes(), self.builder.patched_meson)
        self.assertFalse(self.pending.exists())

    def test_three_patch_source_upgrades_only_meson_then_reentry_keeps_four_patch_receipt(self):
        self.resource_only_tree()
        (self.target / "src" / "tools" / "pathTools.cpp").write_bytes(self.builder.patched_cpp)
        (self.target / "src" / "tools" / "networkTools.cpp").write_bytes(self.builder.patched_network)
        PRODUCER.write_json(self.receipt, {"identity": self.network_identity,
                                           "files": PRODUCER.tree_record(self.target, self.builder)})
        previous = self.receipt.read_bytes()
        self.assertEqual(self.prepare(), self.target)
        self.assertEqual([item[1] for item in self.builder.copy_calls], [self.meson_replacement])
        self.assertEqual((self.target / "meson.build").read_bytes(), self.builder.patched_meson)
        self.assertEqual((self.staging / "libkiwix-before-winsock-link-source.json").read_bytes(), previous)
        current = self.receipt.read_bytes()
        self.assertEqual(json.loads(current)["identity"], self.identity)
        self.builder.copy_calls.clear()
        self.assertEqual(self.prepare(git_side_effect=AssertionError("Reentry must not reapply patches")), self.target)
        self.assertEqual(self.builder.copy_calls, [])
        self.assertEqual(self.receipt.read_bytes(), current)

    def test_unapproved_intermediate_file_is_preserved_and_rejected(self):
        self.resource_only_tree()
        original_replace = Path.replace

        def fail_network_replace(path, target):
            if path == self.network_replacement:
                raise OSError("synthetic second-source replacement failure")
            return original_replace(path, target)

        with mock.patch.object(Path, "replace", new=fail_network_replace):
            with self.assertRaises(OSError):
                self.prepare()
        network = self.target / "src" / "tools" / "networkTools.cpp"
        network.write_bytes(b"preserve unapproved concurrent source change")
        with self.assertRaisesRegex(ValueError, "unapproved intermediate file"):
            self.prepare(git_side_effect=AssertionError("Invalid state must fail before patching"))
        self.assertEqual(network.read_bytes(), b"preserve unapproved concurrent source change")


class CrtHeadersSourceClosureTests(CFixtureTests):
    def setUp(self):
        super().setUp()
        self.workspace = self.root / "maker-workspace"
        self.directory = self.workspace / "source-review" / "crt-headers-closure"
        self.staging = self.workspace / "attempt"
        self.staging.mkdir(parents=True)
        self.builder = PRODUCER.builder_module()
        self.real_digest = self.builder.digest
        self.packages = [
            {"name": "mingw-w64-ucrt-x86_64-crt", "base": "mingw-w64-crt", "version": "fixed-crt-1", "sha256": "1" * 64},
            {"name": "mingw-w64-ucrt-x86_64-headers", "base": "mingw-w64-headers", "version": "fixed-headers-1", "sha256": "2" * 64},
        ]
        records = []
        for package in self.packages:
            buildinfo = self.staging / (package["name"] + "-buildinfo.raw")
            buildinfo.write_bytes(("synthetic BUILDINFO for " + package["name"]).encode("utf-8"))
            records.append({"name": package["name"], "base": package["base"], "version": package["version"],
                            "original_binary": {"sha256": package["sha256"]},
                            "recipe_matches_signed_binary_BUILDINFO": True,
                            "build_info": {"sha256": self.real_digest(buildinfo)}})
        self.mapping = {"packages": records}
        self.mapping_file = self.write_json("maker-workspace/source-review/crt-headers-closure/mapping.json", self.mapping)
        self.payload = self.write("maker-workspace/source-review/crt-headers-closure/shared-source.tar.xz",
                                  b"synthetic shared source archive")
        self.publication_target = "sources/msys2/crt-headers-closure/shared-source.tar.xz"
        whitelist = {"files": [{"file": self.payload.name, "target": self.publication_target,
                                 "bytes": self.payload.stat().st_size, "sha256": self.real_digest(self.payload)}]}
        self.whitelist_file = self.write_json("maker-workspace/source-review/crt-headers-closure/publication-whitelist.json",
                                              whitelist)
        self.reviewed_metadata = {self.mapping_file: self.mapping_file.read_bytes(),
                                  self.whitelist_file: self.whitelist_file.read_bytes()}

    def metadata_digest(self, path):
        path = assert_test_path(path)
        # Only the aggregate reviewed metadata guards are mapped onto tiny fixtures.
        # Package BUILDINFO and publication payload SHA-256 remain actual byte checks.
        if path in self.reviewed_metadata and path.read_bytes() == self.reviewed_metadata[path]:
            return {self.mapping_file: "74f0f3f042c6886044084e97b112765ac4e53521ac1317067343ba2b73b0151c",
                    self.whitelist_file: "477b8716dd389d86353144567f4045dfd94bdcfbc60ff6b2a0fff1f963e31958"}[path]
        return self.real_digest(path)

    def closure(self, packages=None):
        with mock.patch.object(PRODUCER, "STAGING_ROOT", self.workspace), \
                mock.patch.object(self.builder, "digest", side_effect=self.metadata_digest):
            return PRODUCER.crt_headers_source_closure(
                self.packages if packages is None else packages, self.staging, self.builder)

    def test_clean_checkout_binds_bundled_recipes_without_legacy_staging(self):
        directory = PRODUCER.BUNDLED_CRT
        archive = json.loads((directory / "mapping.json").read_bytes())
        packages = []
        for item in archive["packages"]:
            name = item["name"]
            packages.append({"name": name, "base": item["base"], "version": item["version"],
                             "sha256": item["original_binary"]["sha256"]})
            (self.staging / (name + "-buildinfo.raw")).write_bytes(
                (directory / "packages" / name / ".BUILDINFO").read_bytes())
        with mock.patch.object(PRODUCER, "STAGING_ROOT", self.root / "clean"):
            mapping, files, keys = PRODUCER.crt_headers_source_closure(packages, self.staging, self.builder)
        self.assertEqual(mapping, archive)
        self.assertEqual(len(files), 15)
        self.assertEqual(keys, {(item["base"], item["version"]) for item in packages})

    def test_recipe_snapshot_is_complete_in_a_clean_checkout(self):
        inputs = PRODUCER.INPUTS
        PRODUCER.snapshot_recipe(inputs, PRODUCER.validated_inputs(inputs), self.staging, self.builder)
        bundled = self.staging / "build-source/config/kiwix-crt-headers-closure"
        self.assertEqual(self.real_digest(bundled / "publication-whitelist.json"), PRODUCER.BUNDLED_WHITELIST)
        self.assertTrue((bundled / "MSYS2-MINGW-PACKAGES-LICENSE.txt").is_file())
        self.assertTrue((bundled / "packages/mingw-w64-ucrt-x86_64-crt/PKGBUILD").is_file())

    def test_shared_source_binds_both_actual_package_buildinfo_records(self):
        mapping, files, keys = self.closure()
        self.assertEqual(mapping, self.mapping)
        self.assertEqual(files, [(self.payload, self.publication_target)])
        self.assertEqual(keys, {(package["base"], package["version"]) for package in self.packages})

    def test_aggregate_mapping_and_whitelist_hash_changes_are_rejected(self):
        for path in [self.mapping_file, self.whitelist_file]:
            before = path.read_bytes()
            path.write_bytes(before + b"\n")
            with self.subTest(path=path):
                with self.assertRaisesRegex(ValueError, "corresponding-source closure changed"):
                    self.closure()
            path.write_bytes(before)

    def test_changed_binary_version_hash_or_package_identity_is_rejected(self):
        for changes in [{"version": "another-version"}, {"sha256": "3" * 64}, {"name": "another-crt-package"}]:
            packages = [dict(self.packages[0], **changes), self.packages[1]]
            with self.subTest(changes=changes):
                with self.assertRaisesRegex(ValueError, "differs from the approved source closure"):
                    self.closure(packages)

    def test_actual_buildinfo_bytes_must_match_the_reviewed_mapping(self):
        buildinfo = self.staging / (self.packages[0]["name"] + "-buildinfo.raw")
        buildinfo.write_bytes(b"changed actual BUILDINFO")
        with self.assertRaisesRegex(ValueError, "bound to another package BUILDINFO"):
            self.closure()

    def test_publication_payload_sha_is_not_replaced_by_the_metadata_fixture(self):
        before = self.payload.read_bytes()
        self.payload.write_bytes(b"X" + before[1:])
        with self.assertRaisesRegex(ValueError, "publication file changed"):
            self.closure()

    def test_unrelated_packages_do_not_require_crt_source_metadata(self):
        with mock.patch.object(self.builder, "digest", side_effect=AssertionError("No closure file may be read")):
            self.assertEqual(PRODUCER.crt_headers_source_closure(
                [{"base": "mingw-w64-unrelated"}], self.staging, self.builder), (None, [], set()))


class PublicationBindingTests(CFixtureTests):
    def setUp(self):
        super().setUp()
        self.prefix = self.root / "private prefix"
        self.built = self.write("build/zim/libzim.dll", b"synthetic self-built DLL")
        self.installed = self.write("install/lib/LIBZIM.DLL", self.built.read_bytes())
        self.native = self.write("private prefix/bin/support.dll", b"synthetic package DLL")
        self.builder = PRODUCER.builder_module()
        self.projects = [{"target": "zim", "build": str(self.built.parent), "file": str(self.built)}]
        self.upstream = [{"id": "libzim-9.5.0", "published_path": "sources/upstream/libzim.tar.gz",
                          "sha256": "a" * 64}]
        self.packages = [
            {"name": "support-pkg", "base": "support", "version": "1-1"},
            {"name": "crt-pkg", "base": "mingw-w64-crt", "version": "fixed-crt"},
            {"name": "headers-pkg", "base": "mingw-w64-headers", "version": "fixed-headers"},
        ]
        self.source_archives = [
            {"base": "support", "version": "1-1", "published_path": "sources/msys2/support.src.tar.zst",
             "published_signature_path": "sources/msys2/support.src.tar.zst.sig", "sha256": "b" * 64},
            {"base": "mingw-w64-winpthreads", "version": "14.0.0.r598.ge3d18511f-1",
             "published_path": "sources/msys2/shared.src.tar.zst",
             "published_signature_path": "sources/msys2/shared.src.tar.zst.sig", "sha256": "c" * 64},
        ]
        self.shared_sources = {"packages": [{"name": "crt-pkg"}, {"name": "headers-pkg"}]}
        self.files = {"libzim.dll": self.installed, "support.dll": self.native}
        self.owners = {"UCRT64/BIN/SUPPORT.DLL": ["support-pkg"]}
        self.imports = {"libzim.dll": ["SUPPORT.DLL", "KERNEL32.dll"], "support.dll": []}

    def bind(self):
        projects = [dict(project) for project in self.projects]
        packages = [dict(package) for package in self.packages]
        sources, bindings = PRODUCER.publication_bindings(
            projects, packages, self.files, self.owners, self.prefix, self.upstream, self.source_archives,
            self.shared_sources, self.imports,
            [{"project": "zim", "inputs": [{"packages": ["crt-pkg", "support-pkg"]}]}],
            [{"project": "zim", "inputs": [{"packages": ["headers-pkg"]}]}], self.builder)
        return sources, bindings, projects, packages

    def test_installed_copy_matches_actual_build_and_shared_recipe_sources_are_bound(self):
        sources, bindings, projects, packages = self.bind()
        shared_id = "msys2/mingw-w64-winpthreads/14.0.0.r598.ge3d18511f-1"
        self.assertEqual(bindings[0]["origin"], {"kind": "project", "id": "zim"})
        self.assertEqual(bindings[0]["sha256"], self.builder.digest(self.built))
        self.assertEqual(bindings[0]["dependency_files"], ["runtimes/windows-x64-kiwix/support.dll"])
        self.assertEqual(bindings[1]["origin"], {"kind": "package", "names": ["support-pkg"]})
        self.assertEqual(projects[0]["native_package_names"], ["crt-pkg", "headers-pkg", "support-pkg"])
        for package in packages[1:]:
            self.assertEqual(package["source_ids"], [shared_id])
            self.assertEqual(package["evidence_paths"], [
                "build-records/msys2/" + package["name"] + "/.PKGINFO",
                "build-records/msys2/" + package["name"] + "/.BUILDINFO",
                "sources/msys2/crt-headers-closure/mapping.json"])
        for binding in bindings:
            self.assertTrue(set(binding["source_ids"]).issubset(sources))
        for source in sources.values():
            for key in ["path", "signature_path"]:
                if key in source:
                    self.assertFalse(Path(source[key]).is_absolute())
                    self.assertNotIn("..", Path(source[key]).parts)

    def test_same_basename_with_different_actual_bytes_cannot_match_installed_file(self):
        self.installed.write_bytes(b"different installed DLL bytes")
        with self.assertRaisesRegex(ValueError, "no unique actual project binding"):
            self.bind()

    def test_duplicate_actual_basename_and_sha_match_is_rejected(self):
        duplicate = self.write("second-build/LIBZIM.DLL", self.built.read_bytes())
        self.projects.append({"target": "zim", "build": str(duplicate.parent), "file": str(duplicate)})
        with self.assertRaisesRegex(ValueError, "no unique actual project binding"):
            self.bind()

    def test_prefix_runtime_requires_a_known_package_owner(self):
        for owners in [{}, {"ucrt64/bin/support.dll": ["unknown-package"]}]:
            self.owners = owners
            with self.subTest(owners=owners):
                with self.assertRaises((ValueError, KeyError)):
                    self.bind()

    def test_runtime_source_references_must_be_in_the_published_source_index(self):
        self.upstream = []
        with self.assertRaisesRegex(ValueError, "unpublished source"):
            self.bind()


class NativeEnvironmentTests(CFixtureTests):
    def setUp(self):
        super().setUp()
        self.prefix = self.root / "UCRT64 tools"
        self.install = self.root / "installed libraries 中文"
        self.staging = self.root / "build staging"
        self.staging.mkdir()

    def environment(self):
        with mock.patch.dict(PRODUCER.os.environ, {"SystemRoot": "C:\\Windows", "PATH": "rogue-path",
                                                  "CXXFLAGS": "-march=native", "PYTHONPATH": "rogue-python"}):
            return PRODUCER.build_environment(self.prefix, self.install, self.staging)

    def configured_sample(self, options=()):
        environment = self.environment()
        source = self.root / "source"
        source.mkdir()
        self.write("build staging/build/sample/meson-private/coredata.dat", b"synthetic configured marker")
        self.write_json("build staging/build/sample/compile_commands.json", [])
        with mock.patch.object(PRODUCER, "run_build", side_effect=AssertionError("No compiler may run")):
            result = PRODUCER.meson_build(source, "sample", "sample", list(options), self.prefix, self.install,
                                          self.staging, environment, configure_only=True)
        self.assertTrue(result["configured"])
        marker = self.staging / "sample-build-command.json"
        return source, environment, marker, json.loads(marker.read_text(encoding="utf-8"))

    def legacy_identity(self, identity, map_only=False):
        legacy = dict(identity)
        legacy["command"] = list(identity["command"])
        maps = [value for value in legacy["command"] if value.startswith("-Dcpp_link_args=")]
        self.assertEqual(len(maps), 1)
        if map_only:
            arguments = json.loads(maps[0].removeprefix("-Dcpp_link_args="))
            self.assertEqual(len([value for value in arguments if value.startswith("-Wl,-Map=")]), 1)
            legacy["command"][legacy["command"].index(maps[0])] = "-Dcpp_link_args=" + arguments[-1]
        else:
            legacy["command"].remove(maps[0])
        return legacy

    def test_include_path_with_spaces_is_quoted_and_install_lib_is_on_path(self):
        environment = self.environment()
        expected = subprocess.list2cmdline(["-march=x86-64", "-mtune=generic", "-I" + str(self.install / "include")])
        self.assertEqual(environment["CXXFLAGS"], expected)
        self.assertEqual(environment["PATH"].split(os.pathsep)[:3],
                         [str(self.install / "bin"), str(self.install / "lib"), str(self.prefix / "bin")])
        self.assertNotIn("rogue-path", environment["PATH"])
        self.assertNotIn("PYTHONPATH", environment)
        self.assertEqual(environment["MAKEFLAGS"], "-j1")
        self.assertEqual(environment["CMAKE_BUILD_PARALLEL_LEVEL"], "1")
        self.assertEqual(environment["TEMP"], str(self.staging / "tmp"))

    def test_environment_is_bound_to_meson_configuration_identity(self):
        source, environment, marker, identity = self.configured_sample()
        with mock.patch.object(PRODUCER, "run_build", side_effect=AssertionError("No compiler may run")):
            self.assertEqual(identity["environment"]["CXXFLAGS"], environment["CXXFLAGS"])
            self.assertEqual(identity["environment"]["PATH"], environment["PATH"])
            changed = dict(environment, CXXFLAGS=environment["CXXFLAGS"] + " -DCHANGED=1")
            with self.assertRaisesRegex(ValueError, "existing build command changed"):
                PRODUCER.meson_build(source, "sample", "sample", [], self.prefix, self.install,
                                      self.staging, changed, configure_only=True)
        self.assertEqual(json.loads(marker.read_text(encoding="utf-8")), identity)

    def test_current_identity_has_one_link_map_option_and_does_not_reconfigure(self):
        source, environment, marker, identity = self.configured_sample()
        inherited_flags = ["-march=x86-64", "-mtune=generic", "-I" + str(self.install / "include")]
        link_flags = [*inherited_flags, "-Wl,-Map=" + (self.staging / "linkmaps" / "sample.map").as_posix()]
        expected = "-Dcpp_link_args=" + json.dumps(link_flags)
        self.assertEqual(identity["command"].count(expected), 1)
        self.assertEqual([value for value in identity["command"] if value.startswith("-Dcpp_link_args=")], [expected])
        self.assertEqual(json.loads(expected.removeprefix("-Dcpp_link_args="))[:3], inherited_flags)
        self.assertIn('"-I' + str(self.install / "include") + '"', environment["CXXFLAGS"])
        with mock.patch.object(PRODUCER, "run_build") as run_build:
            PRODUCER.meson_build(source, "sample", "sample", [], self.prefix, self.install,
                                 self.staging, environment, configure_only=True)
        run_build.assert_not_called()
        self.assertEqual(json.loads(marker.read_text(encoding="utf-8")), identity)
        self.assertEqual(list(self.staging.glob("sample-before-linkmap-*.json")), [])

    def test_old_map_only_identity_migrates_once_and_preserves_prior_log(self):
        source, environment, marker, identity = self.configured_sample()
        legacy = self.legacy_identity(identity, map_only=True)
        self.write_json("build staging/sample-build-command.json", legacy)
        original = marker.read_bytes()
        old_log = self.write("build staging/sample-linkmap-reconfigure.log", b"original map-only configure log")
        with mock.patch.object(PRODUCER, "run_build") as run_build:
            PRODUCER.meson_build(source, "sample", "sample", [], self.prefix, self.install,
                                 self.staging, environment, configure_only=True)
        self.assertEqual(run_build.call_count, 1)
        self.assertEqual([str(value) for value in run_build.call_args.args[0]], identity["command"] + ["--reconfigure"])
        suffix = hashlib.sha256(original).hexdigest()[:16]
        self.assertEqual((self.staging / ("sample-before-linkmap-" + suffix + ".json")).read_bytes(), original)
        self.assertEqual((self.staging / ("sample-before-reconfigure-" + suffix + ".log")).read_bytes(), old_log.read_bytes())
        self.assertEqual(json.loads(marker.read_text(encoding="utf-8")), identity)

    def test_legacy_identity_only_missing_map_reconfigures_and_preserves_original(self):
        source, environment, marker, identity = self.configured_sample(options=["-Ddoc=false"])
        self.write_json("build staging/sample-build-command.json", self.legacy_identity(identity))
        original = marker.read_bytes()
        with mock.patch.object(PRODUCER, "run_build") as run_build:
            PRODUCER.meson_build(source, "sample", "sample", ["-Ddoc=false"], self.prefix, self.install,
                                 self.staging, environment, configure_only=True)
        self.assertEqual(run_build.call_count, 1)
        self.assertEqual([str(value) for value in run_build.call_args.args[0]], identity["command"] + ["--reconfigure"])
        self.assertEqual(run_build.call_args.args[1], self.staging / "sample-linkmap-reconfigure.log")
        history = self.staging / ("sample-before-linkmap-" + hashlib.sha256(original).hexdigest()[:16] + ".json")
        self.assertEqual(history.read_bytes(), original)
        self.assertEqual(json.loads(marker.read_text(encoding="utf-8")), identity)

    def test_non_map_command_environment_and_target_changes_remain_rejected(self):
        source, environment, marker, identity = self.configured_sample(options=["-Ddoc=false"])
        for change in ["option", "environment", "target", "buildtype", "map_only_flags"]:
            previous = self.legacy_identity(identity, map_only=change == "map_only_flags")
            if change == "option":
                previous["command"].remove("-Ddoc=false")
            elif change == "environment":
                previous["environment"] = dict(previous["environment"], CXXFLAGS="changed flags")
            elif change == "target":
                previous["target"] = "another-target"
            elif change == "buildtype":
                previous["command"][previous["command"].index("--buildtype=release")] = "--buildtype=debug"
            else:
                index = next(index for index, value in enumerate(previous["command"])
                             if value.startswith("-Dcpp_link_args="))
                previous["command"][index] += " -DUNAPPROVED=1"
            self.write_json("build staging/sample-build-command.json", previous)
            original = marker.read_bytes()
            with self.subTest(change=change), mock.patch.object(PRODUCER, "run_build") as run_build:
                with self.assertRaisesRegex(ValueError, "existing build command changed"):
                    PRODUCER.meson_build(source, "sample", "sample", ["-Ddoc=false"], self.prefix, self.install,
                                          self.staging, environment, configure_only=True)
            run_build.assert_not_called()
            self.assertEqual(marker.read_bytes(), original)
        self.assertEqual(list(self.staging.glob("sample-before-linkmap-*.json")), [])

    def test_failed_link_map_reconfigure_keeps_legacy_marker_and_history(self):
        source, environment, marker, identity = self.configured_sample()
        self.write_json("build staging/sample-build-command.json", self.legacy_identity(identity))
        original = marker.read_bytes()
        with mock.patch.object(PRODUCER, "run_build", side_effect=RuntimeError("synthetic configure failure")):
            with self.assertRaisesRegex(RuntimeError, "synthetic configure failure"):
                PRODUCER.meson_build(source, "sample", "sample", [], self.prefix, self.install,
                                      self.staging, environment, configure_only=True)
        self.assertEqual(marker.read_bytes(), original)
        history = self.staging / ("sample-before-linkmap-" + hashlib.sha256(original).hexdigest()[:16] + ".json")
        self.assertEqual(history.read_bytes(), original)

    def test_modified_preserved_history_blocks_reconfigure_without_overwrite(self):
        source, environment, marker, identity = self.configured_sample()
        self.write_json("build staging/sample-build-command.json", self.legacy_identity(identity))
        original = marker.read_bytes()
        history = self.staging / ("sample-before-linkmap-" + hashlib.sha256(original).hexdigest()[:16] + ".json")
        history.write_bytes(b"preserve modified history")
        with mock.patch.object(PRODUCER, "run_build") as run_build:
            with self.assertRaisesRegex(ValueError, "preserved original build command changed"):
                PRODUCER.meson_build(source, "sample", "sample", [], self.prefix, self.install,
                                      self.staging, environment, configure_only=True)
        run_build.assert_not_called()
        self.assertEqual(history.read_bytes(), b"preserve modified history")
        self.assertEqual(marker.read_bytes(), original)


class RecursiveImportTests(CFixtureTests):
    def setUp(self):
        super().setUp()
        self.prefix = self.root / "native prefix"
        self.install = self.root / "installed libraries"
        self.staging = self.root / "import audit"
        self.staging.mkdir()
        self.executable = self.write("build/kiwix-serve.exe", b"synthetic EXE")
        self.builder = SmallFileBuilder()

    def inspect(self, outputs):
        def objdump(command, log, environment):
            self.assertEqual(command[:2], [self.prefix / "bin" / "objdump.exe", "-p"])
            return outputs[Path(command[-1]).name.casefold()].encode("utf-8")

        with mock.patch.object(PRODUCER, "run", side_effect=objdump):
            return PRODUCER.recursive_imports(self.executable, self.prefix, self.install,
                                              self.staging, {}, self.builder)

    def test_dependency_is_found_in_install_lib_and_recursed(self):
        kiwix = self.write("installed libraries/lib/libkiwix.dll", b"synthetic Kiwix DLL")
        zim = self.write("native prefix/bin/libzim.dll", b"synthetic ZIM DLL")
        outputs = {
            "kiwix-serve.exe": "file format pei-x86-64\nDLL Name: LiBKIWIX.DlL\nDLL Name: KERNEL32.dll\n",
            "libkiwix.dll": "file format pei-x86-64\nDLL Name: libzim.dll\nDLL Name: ucrtbase.dll\n",
            "libzim.dll": "file format pei-x86-64\nDLL Name: api-ms-win-crt-runtime-l1-1-0.dll\n",
        }
        files, graph = self.inspect(outputs)
        self.assertEqual(files["libkiwix.dll"], kiwix)
        self.assertEqual(files["libzim.dll"], zim)
        self.assertEqual(set(files), {"kiwix-serve.exe", "libkiwix.dll", "libzim.dll"})
        self.assertIn("libzim.dll", graph["libkiwix.dll"])
        self.assertEqual(json.loads((self.staging / "recursive-pe-imports.json").read_text(encoding="utf-8")), graph)

    def test_same_named_dlls_with_different_bytes_are_rejected_before_tools(self):
        self.write("installed libraries/lib/shared.dll", b"first")
        self.write("native prefix/bin/shared.dll", b"other")
        with mock.patch.object(PRODUCER, "run", side_effect=AssertionError("Duplicate rejection must precede objdump")):
            with self.assertRaisesRegex(ValueError, "Different native DLLs"):
                PRODUCER.recursive_imports(self.executable, self.prefix, self.install,
                                          self.staging, {}, self.builder)

    def test_identical_duplicates_are_accepted(self):
        self.write("installed libraries/lib/shared.dll", b"same")
        duplicate = self.write("native prefix/bin/shared.dll", b"same")
        files, _ = self.inspect({"kiwix-serve.exe": "pei-x86-64\nDLL Name: shared.dll\n",
                                 "shared.dll": "pei-x86-64\nDLL Name: KERNEL32.dll\n"})
        self.assertEqual(files["shared.dll"], duplicate)

    def test_missing_non_system_dll_and_wrong_child_architecture_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "non-system DLL is missing"):
            self.inspect({"kiwix-serve.exe": "pei-x86-64\nDLL Name: missing.dll\n"})
        self.write("installed libraries/lib/wrong.dll", b"synthetic 32-bit DLL")
        with self.assertRaisesRegex(ValueError, "not a Windows x64 PE"):
            self.inspect({"kiwix-serve.exe": "pei-x86-64\nDLL Name: wrong.dll\n",
                          "wrong.dll": "file format pei-i386\n"})


class LinkerInputPackageTests(CFixtureTests):
    def setUp(self):
        super().setUp()
        self.prefix = self.root / "native prefix"
        self.install = self.root / "installed libraries"
        self.staging = self.root / "audit"
        self.staging.mkdir()
        self.build = self.root / "build" / "kiwix"
        self.build.mkdir(parents=True)
        self.output = self.write("build/kiwix/libkiwix-14.dll", b"synthetic PE output")
        self.link_map = self.root / "linker.map"
        self.projects = [{"build": str(self.build), "target": "kiwix", "link_map": str(self.link_map),
                          "file": str(self.output)}]
        self.builder = SmallFileBuilder()

    def map_inputs(self, values):
        self.link_map.write_bytes(("\r\n".join("LOAD " + value for value in values) + "\r\n").encode("utf-8"))

    def inspect(self, owners):
        return PRODUCER.linker_input_packages(self.projects, self.prefix, self.install,
                                              owners, self.staging, self.builder)

    def test_static_crt_owner_is_added_while_build_and_install_inputs_need_no_package(self):
        crt = self.write("native prefix/lib/dllcrt2.o", b"synthetic CRT object")
        compiled = self.write("build/kiwix/compiled.o", b"synthetic compiled object")
        import_library = self.write("installed libraries/lib/libkiwix.dll.a", b"synthetic import library")
        package = "mingw-w64-ucrt-x86_64-crt"
        self.map_inputs([crt.as_posix(), "compiled.o", import_library.as_posix(), crt.as_posix()])
        packages, records = self.inspect({"UCRT64/LIB/DLLCRT2.O": [package]})
        self.assertEqual(packages, {package})
        inputs = {Path(item["path"]): item for item in records[0]["inputs"]}
        self.assertEqual(len(inputs), 3)
        self.assertEqual(inputs[crt]["packages"], [package])
        self.assertEqual(inputs[compiled]["packages"], [])
        self.assertEqual(inputs[import_library]["packages"], [])
        self.assertEqual(inputs[crt]["sha256"], hashlib.sha256(crt.read_bytes()).hexdigest())
        self.assertEqual(records[0]["link_map_sha256"], hashlib.sha256(self.link_map.read_bytes()).hexdigest())
        self.assertEqual(json.loads((self.staging / "linker-input-packages.json").read_text(encoding="utf-8")), records)

    def test_private_prefix_input_without_a_locked_owner_is_rejected(self):
        unowned = self.write("native prefix/lib/unowned.a", b"unowned archive")
        self.map_inputs([unowned.as_posix()])
        with self.assertRaisesRegex(ValueError, "no locked package owner"):
            self.inspect({})
        self.assertFalse((self.staging / "linker-input-packages.json").exists())

    def test_input_outside_all_private_prefixes_is_rejected(self):
        outside = self.write("outside/input.a", b"preserve outside input")
        self.map_inputs([outside.as_posix()])
        with self.assertRaisesRegex(ValueError, "outside the private build prefixes"):
            self.inspect({})
        self.assertEqual(outside.read_bytes(), b"preserve outside input")

    def test_missing_loaded_file_is_rejected(self):
        self.map_inputs(["missing.o"])
        with self.assertRaisesRegex(ValueError, "linker input is unavailable"):
            self.inspect({})

    def test_linker_map_without_load_entries_is_rejected(self):
        self.link_map.write_text("Linker script and memory map\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "no loaded inputs"):
            self.inspect({})

    def test_exact_gnu_pe_generated_inputs_are_recorded_without_disk_files(self):
        crt = self.write("native prefix/lib/dllcrt2.o", b"synthetic CRT object")
        generated = ["dll stuff", "libkiwix_14_dll_rtr123456.o", "libkiwix_14_dll_ertr654321.o"]
        self.map_inputs([crt.as_posix(), *generated])
        packages, records = self.inspect({"ucrt64/lib/dllcrt2.o": ["crt-package"]})
        self.assertEqual(packages, {"crt-package"})
        self.assertEqual(records[0]["GNU_PE_linker_generated_inputs"], sorted(generated))
        self.assertEqual(len(records[0]["inputs"]), 1)
        for name in generated:
            self.assertFalse((self.build / name).exists())

    def test_generated_input_near_misses_remain_missing_file_errors(self):
        crt = self.write("native prefix/lib/dllcrt2.o", b"synthetic CRT object")
        for name in ["dll  stuff", "dll stuff-more", "other_dll_rtr123456.o",
                     "libkiwix_14_dll_rtr12345.o", "libkiwix_14_dll_rtr1234567.o",
                     "libkiwix_14_dll_etr123456.o", "./libkiwix_14_dll_rtr123456.o"]:
            self.map_inputs([crt.as_posix(), name])
            with self.subTest(name=name):
                with self.assertRaisesRegex(ValueError, "linker input is unavailable"):
                    self.inspect({"ucrt64/lib/dllcrt2.o": ["crt-package"]})

    def test_generated_inputs_alone_do_not_replace_actual_loaded_file_evidence(self):
        self.map_inputs(["dll stuff", "libkiwix_14_dll_rtr123456.o"])
        with self.assertRaisesRegex(ValueError, "no loaded inputs"):
            self.inspect({})


class CompilerInputPackageTests(CFixtureTests):
    def setUp(self):
        super().setUp()
        self.prefix = self.root / "native prefix"
        self.build = self.root / "build" / "kiwix"
        self.build.mkdir(parents=True)
        self.staging = self.root / "audit"
        self.staging.mkdir()
        self.projects = [{"build": str(self.build), "target": "kiwix"}]

    def inspect(self, lines, owners):
        output = ("compiled.cpp.o: #deps 4, deps mtime 1 (VALID)\r\n" +
                  "".join("    " + line + "\r\n" for line in lines)).encode("utf-8")
        with mock.patch.object(PRODUCER, "run", return_value=output) as run:
            result = PRODUCER.compiler_input_packages(self.projects, self.prefix, owners, self.staging, {})
        self.assertEqual(run.call_args.args[0], [self.prefix / "bin" / "ninja.exe", "-C", self.build, "-t", "deps"])
        return result

    def test_native_header_owners_are_deduplicated_from_actual_dependency_lines(self):
        header = self.write("native prefix/include/header.h", b"synthetic native header")
        self.write("build/kiwix/generated.h", b"synthetic generated header")
        packages, records = self.inspect([header.as_posix(), "generated.h", header.as_posix()],
                                         {"UCRT64/INCLUDE/HEADER.H": ["headers-package"]})
        self.assertEqual(packages, {"headers-package"})
        self.assertEqual(records[0]["inputs"], [{"path": "ucrt64/include/header.h", "packages": ["headers-package"]}])
        self.assertEqual(json.loads((self.staging / "compiler-input-packages.json").read_text(encoding="utf-8")), records)

    def test_native_header_without_locked_owner_is_rejected(self):
        header = self.write("native prefix/include/unowned.h", b"unowned header")
        with self.assertRaisesRegex(ValueError, "compiler dependency has no locked package owner"):
            self.inspect([header.as_posix()], {})
        self.assertFalse((self.staging / "compiler-input-packages.json").exists())

    def test_no_native_header_evidence_is_rejected(self):
        self.write("build/kiwix/generated.h", b"synthetic generated header")
        with self.assertRaisesRegex(ValueError, "no native header inputs"):
            self.inspect(["generated.h"], {})


if __name__ == "__main__":
    unittest.main()
