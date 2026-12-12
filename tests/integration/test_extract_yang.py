import unittest

from scripts.extract_yang import MODULES, REVISION, extract


def draft_block(module):
    return f'''   <CODE BEGINS> file "{module}@{REVISION}.yang"

   module {module} {{
     namespace "urn:ietf:params:xml:ns:yang:{module}";
Homma, et al.                  Expires March 2027                 [Page 1]
\f
Internet-Draft          YANG-CMIS-Access-Control          September 2026
     revision "{REVISION}";
     description "Copyright and BSD License";
   }}

   <CODE ENDS>
'''


class ExtractTests(unittest.TestCase):
    def test_paginated_input(self):
        source = "\n".join(map(draft_block, MODULES))
        files = dict(extract(source))
        for module in MODULES:
            content = files[f"{module}@{REVISION}.yang"]
            self.assertTrue(content.startswith(f"module {module} {{"))
            self.assertNotIn("Page 1", content)
            self.assertNotIn("Internet-Draft", content)
            self.assertIn("BSD License", content)

    def test_reject_wrong_revision(self):
        source = "\n".join(map(draft_block, MODULES)).replace(REVISION, "2025-01-01")
        with self.assertRaises(ValueError):
            dict(extract(source))
