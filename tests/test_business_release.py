"""Offline release checks. No production credentials, database or messages."""
import ast
import pathlib
import subprocess
import tempfile
import unittest
from decimal import Decimal
import re

ROOT=pathlib.Path(__file__).resolve().parents[1]
MODULES={"admin_mini_app.py":"JS","admin_web_orders.py":"ORDERS_JS","admin_web_delivery.py":"DELIVERY_JS","admin_web_catalog.py":"CATALOG_JS","admin_catalog_pro.py":"PRO_JS","admin_web_customers.py":"CUSTOMERS_JS","admin_web_loyalty.py":"LOYALTY_JS","admin_web_finance.py":"FINANCE_JS","admin_web_marketing.py":"MARKETING_JS","admin_web_settings.py":"SETTINGS_JS"}

def parsed(file):
    return ast.parse((ROOT/file).read_text(encoding="utf-8"),filename=file)

def literal(file,name):
    for n in parsed(file).body:
        if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id==name for t in n.targets):
            return ast.literal_eval(n.value)
    raise AssertionError(f"{file}: missing {name}")

def functions(file,names,env):
    tree=ast.Module(body=[n for n in parsed(file).body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef)) and n.name in names],type_ignores=[])
    exec(compile(tree,file,"exec"),env)
    return env

class ReleaseChecks(unittest.TestCase):
    def test_python_syntax(self):
        for file in ROOT.glob("*.py"):
            with self.subTest(file=file.name):
                compile(file.read_text(encoding="utf-8"),str(file),"exec")
    def test_combined_javascript(self):
        js="\n".join(literal(file,name) for file,name in MODULES.items())+"\nstart();\n"
        with tempfile.TemporaryDirectory() as tmp:
            path=pathlib.Path(tmp)/"admin.js"
            path.write_text(js,encoding="utf-8")
            subprocess.run(["node","--check",str(path)],check=True)
    def test_navigation(self):
        html=literal("admin_mini_app.py","HTML")
        js=literal("admin_mini_app.py","JS")
        tabs=re.findall(r'data-tab="([^"]+)"',html)
        declared=re.search(r"const tabs=\[([^\]]+)\]",js)
        self.assertIsNotNone(declared)
        self.assertEqual(set(tabs),set(ast.literal_eval("["+declared[1]+"]")))
        self.assertEqual(len(tabs),len(set(tabs)))
        ids=re.findall(r'\bid="([^"]+)"',html)
        self.assertEqual(len(ids),len(set(ids)))
    def test_delivery_rules(self):
        f=functions("admin_web_delivery.py",{"allowed"},{"ACTIVE":{"accepted","shipped"}})["allowed"]
        self.assertEqual(f({"status":"completed","np_return_status":"none"}),[])
        self.assertEqual(f({"status":"new","np_return_status":"none"}),[])
        self.assertIn("main",f({"status":"accepted","np_return_status":"none"}))
        base={"status":"shipped","np_return_status":"returned","np_return_ttn":"12345678901234","np_return_status_code":9}
        self.assertNotIn("reship",f(base))
        self.assertIn("reship",f({**base,"np_returned_at":"2026-01-01"}))
        self.assertIn("cancel_return",f({**base,"np_returned_at":"2026-01-01"}))
    def test_finance_amounts(self):
        from decimal import InvalidOperation
        f=functions("admin_finance.py",{"amount"},{"Decimal":Decimal,"InvalidOperation":InvalidOperation})["amount"]
        self.assertEqual(f("500,25"),Decimal("500.25"))
        for raw in ("NaN","Infinity","-1","0.001","1000000000"):
            with self.subTest(raw=raw),self.assertRaises(ValueError):
                f(raw)
    def test_marketing_limits(self):
        f=functions("admin_web_marketing.py",{"integer"},{})["integer"]
        self.assertEqual(f(72,24,720),72)
        for raw in (23,721,True,"72"):
            with self.assertRaises(ValueError):f(raw,24,720)

if __name__=="__main__":
    unittest.main(verbosity=2)
