import tempfile
import unittest
from unittest.mock import patch

from cryptography import x509

from core.label_verification_certificates import ensure_local_server_certificate


class TestLabelVerificationCertificates(unittest.TestCase):
    def test_unicode_hostname_is_encoded_for_dns_subject_alternative_names(self):
        with tempfile.TemporaryDirectory() as cert_dir:
            with patch(
                "core.label_verification_certificates.get_local_ipv4_addresses",
                return_value=["192.168.1.10"],
            ):
                with patch("socket.gethostname", return_value="büro-pc"):
                    _, certificate_path, _ = ensure_local_server_certificate(cert_dir)

            certificate = x509.load_pem_x509_certificate(
                certificate_path.read_bytes()
            )
            dns_names = certificate.extensions.get_extension_for_class(
                x509.SubjectAlternativeName
            ).value.get_values_for_type(x509.DNSName)

        self.assertIn("xn--bro-pc-3ya", dns_names)
        self.assertIn("xn--bro-pc-3ya.local", dns_names)


if __name__ == "__main__":
    unittest.main()
