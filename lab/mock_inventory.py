#!/usr/bin/env python3
"""Offline SOAP inventory reconciliation lab using a fictional provider contract.

No live provider protocol, authentication, URLs, credentials or network calls.
"""
import argparse
import json
from pathlib import Path
import re
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

SOAP="{http://schemas.xmlsoap.org/soap/envelope/}"
MOCK="{urn:ds9:synthetic:inventory:v1}"
MAX_XML=256*1024
MAX_ITEMS=1000
SKU=re.compile(r"[A-Za-z0-9._-]{1,64}\Z",re.ASCII)
QTY=re.compile(r"(0|[1-9][0-9]{0,6})\Z",re.ASCII)

def parse_snapshot(raw):
    if len(raw)>MAX_XML:
        raise ValueError("Synthetic response exceeds size limit")
    text=raw.decode("utf-8")
    if "<!" in text or "<?" in text:
        raise ValueError("Declarations, DTDs and processing instructions are not supported")
    try:
        root=ET.fromstring(text)
    except ET.ParseError as exc:
        raise ValueError("Malformed synthetic XML") from exc
    if root.tag!=SOAP+"Envelope" or len(root)!=1 or root[0].tag!=SOAP+"Body":
        raise ValueError("Unexpected SOAP envelope")
    body=root[0]
    if len(body)!=1 or body[0].tag!=MOCK+"StockSnapshot":
        raise ValueError("Only the fictional StockSnapshot contract is supported")
    snapshot=body[0]
    for container in (root, body, snapshot, *snapshot):
        if container.attrib or (container.text or "").strip() or any(
            (child.tail or "").strip() for child in container
        ):
            raise ValueError("Unexpected attributes or text in stock response")
    if len(snapshot)>MAX_ITEMS:
        raise ValueError("Too many inventory entries")
    items={}
    for item in snapshot:
        if item.tag!=MOCK+"Item" or item.attrib or len(item)!=2 or [x.tag for x in item]!=[MOCK+"Sku",MOCK+"Quantity"]:
            raise ValueError("Invalid stock item")
        sku,quantity=item
        if len(sku) or len(quantity) or sku.attrib or quantity.attrib or not SKU.fullmatch(sku.text or "") or not QTY.fullmatch(quantity.text or ""):
            raise ValueError("Invalid SKU or quantity")
        key=sku.text.upper()
        if key in items:
            raise ValueError("Duplicate SKU")
        items[key]=int(quantity.text)
    return items

def reconcile(current,incoming):
    return {"unchanged":sorted(k for k in current.keys()&incoming.keys() if current[k]==incoming[k]),
            "changed":[{"sku":k,"before":current[k],"after":incoming[k]} for k in sorted(current.keys()&incoming.keys()) if current[k]!=incoming[k]],
            "missing":sorted(current.keys()-incoming.keys()),
            "new":[{"sku":k,"quantity":incoming[k]} for k in sorted(incoming.keys()-current.keys())],
            "mode":"preview-only","applied":False}

def fixture(items):
    root=ET.Element(SOAP+"Envelope")
    body=ET.SubElement(root,SOAP+"Body")
    snapshot=ET.SubElement(body,MOCK+"StockSnapshot")
    for name,quantity in items:
        item=ET.SubElement(snapshot,MOCK+"Item")
        ET.SubElement(item,MOCK+"Sku").text=name
        ET.SubElement(item,MOCK+"Quantity").text=str(quantity)
    return ET.tostring(root,encoding="utf-8")

def demo():
    current=parse_snapshot(fixture([("DEMO-A",10),("DEMO-B",4)]))
    incoming=parse_snapshot(fixture([("DEMO-A",7),("DEMO-C",2)]))
    report=reconcile(current,incoming)
    if report["changed"]!=[{"sku":"DEMO-A","before":10,"after":7}] or report["missing"]!=["DEMO-B"] or report["applied"]:
        raise RuntimeError("Unexpected synthetic reconciliation")
    print(json.dumps(report,indent=2))
    print("PASS: synthetic preview only; no live provider contacted.")
    return 0

class Checks(unittest.TestCase):
    def test_compare_files_without_mutation(self):
        with tempfile.TemporaryDirectory() as folder:
            a,b=Path(folder)/'reference.xml',Path(folder)/'incoming.xml'
            a.write_bytes(fixture([('DEMO-A',10)]))
            b.write_bytes(fixture([('DEMO-A',7),('DEMO-B',2)]))
            before=a.read_bytes(),b.read_bytes()
            report=compare_files(a,b)
            self.assertEqual(report['quantity_delta'],-1)
            self.assertEqual(report['incoming_items'],2)
            self.assertFalse(report['applied'])
            self.assertEqual((a.read_bytes(),b.read_bytes()),before)
    def test_unexpected_content(self):
        for change in ("attribute", "text", "tail"):
            root=ET.fromstring(fixture([("ABC",3)]))
            if change=="attribute":
                root[0][0].set("partial","true")
            elif change=="text":
                root[0].text="unexpected"
            else:
                root[0][0][0][0].tail="unexpected"
            with self.subTest(change=change), self.assertRaises(ValueError):
                parse_snapshot(ET.tostring(root))

    def test_valid(self):
        self.assertEqual(parse_snapshot(fixture([("ABC",0),("DEF",42)])),{"ABC":0,"DEF":42})
    def test_duplicate(self):
        with self.assertRaises(ValueError):parse_snapshot(fixture([("ABC",1),("abc",2)]))
    def test_negative(self):
        with self.assertRaises(ValueError):parse_snapshot(fixture([("ABC",-1)]))
    def test_invalid_sku(self):
        with self.assertRaises(ValueError):parse_snapshot(fixture([("bad sku",1)]))
    def test_dtd(self):
        with self.assertRaises(ValueError):parse_snapshot(b'<!DOCTYPE x [<!ENTITY a "x">]><x>&a;</x>')
    def test_wrong_contract(self):
        with self.assertRaises(ValueError):parse_snapshot(b"<snapshot/>")
    def test_size(self):
        with self.assertRaises(ValueError):parse_snapshot(b"x"*(MAX_XML+1))
    def test_malformed(self):
        with self.assertRaises(ValueError):parse_snapshot(b"<x>")
    def test_preview(self):
        a={"A":1,"B":3};b={"A":2,"C":4}
        r=reconcile(a,b)
        self.assertEqual(r["changed"],[{"sku":"A","before":1,"after":2}])
        self.assertEqual(r["missing"],["B"]);self.assertFalse(r["applied"])
        self.assertEqual(a,{"A":1,"B":3})

def compare_files(reference,incoming):
    # Fictional contract only; bounded reads from trusted local files.
    def load(path):
        with Path(path).open('rb') as source:
            return parse_snapshot(source.read(MAX_XML+1))
    a,b=load(reference),load(incoming)
    report=reconcile(a,b)
    report['reference_items']=len(a)
    report['incoming_items']=len(b)
    report['quantity_delta']=sum(b.values())-sum(a.values())
    return report

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode",choices=["demo","self-test","compare"])
    parser.add_argument("reference",nargs="?")
    parser.add_argument("incoming",nargs="?")
    args=parser.parse_args()
    if args.mode=="compare":
        if not args.reference or not args.incoming:parser.error("compare requires two fictional XML snapshot files")
        try:print(json.dumps(compare_files(args.reference,args.incoming),indent=2));return 0
        except (OSError,ValueError) as e:print("Comparison stopped: "+str(e),file=sys.stderr);return 2
    if args.reference or args.incoming:parser.error("Unexpected file arguments")
    if args.mode=="demo":return demo()
    return 0 if unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(Checks)).wasSuccessful() else 2

if __name__=="__main__":
    sys.exit(main())
