import os
from xml.sax.saxutils import escape

OUT_DIR = r"C:\Users\huy83\Downloads\OCR\TIA_Projects\scripts\xml_blocks"
os.makedirs(OUT_DIR, exist_ok=True)

DOC_HEADER = """<?xml version="1.0" encoding="utf-8"?>
<Document>
  <Engineering version="V17" />
  <DocumentInfo>
    <Created>2026-12-10T20:40:00Z</Created>
    <ExportSetting>None</ExportSetting>
    <InstalledProducts>
      <Product>
        <DisplayName>Totally Integrated Automation Portal</DisplayName>
        <DisplayVersion>V17</DisplayVersion>
      </Product>
    </InstalledProducts>
  </DocumentInfo>"""

def compile_unit(uid_start: int, title: str, parts_xml: str, wires_xml: str) -> tuple[str, int]:
    cu_id = uid_start
    t_id = uid_start + 1
    ti_id = uid_start + 2
    c_id = uid_start + 3
    ci_id = uid_start + 4
    xml = f"""      <SW.Blocks.CompileUnit ID="{cu_id:X}" CompositionName="CompileUnits">
        <AttributeList>
          <NetworkSource>
            <FlgNet xmlns="http://www.siemens.com/automation/Openness/SW/NetworkSource/FlgNet/v4">
              <Parts>
{parts_xml}
              </Parts>
              <Wires>
{wires_xml}
              </Wires>
            </FlgNet>
          </NetworkSource>
          <ProgrammingLanguage>LAD</ProgrammingLanguage>
        </AttributeList>
        <ObjectList>
          <MultilingualText ID="{c_id:X}" CompositionName="Comment">
            <ObjectList>
              <MultilingualTextItem ID="{ci_id:X}" CompositionName="Items">
                <AttributeList>
                  <Culture>en-US</Culture>
                  <Text />
                </AttributeList>
              </MultilingualTextItem>
            </ObjectList>
          </MultilingualText>
          <MultilingualText ID="{t_id:X}" CompositionName="Title">
            <ObjectList>
              <MultilingualTextItem ID="{ti_id:X}" CompositionName="Items">
                <AttributeList>
                  <Culture>en-US</Culture>
                  <Text>{escape(title)}</Text>
                </AttributeList>
              </MultilingualTextItem>
            </ObjectList>
          </MultilingualText>
        </ObjectList>
      </SW.Blocks.CompileUnit>"""
    return xml, uid_start + 5

def access_global(uid: int, name: str) -> str:
    return f"""                <Access Scope="GlobalVariable" UId="{uid}">
                  <Symbol>
                    <Component Name="{name}" />
                  </Symbol>
                </Access>"""

def access_literal(uid: int, datatype: str, value: str) -> str:
    if datatype == "Time":
        return f"""                <Access Scope="TypedConstant" UId="{uid}">
                  <Constant>
                    <ConstantValue>{value}</ConstantValue>
                  </Constant>
                </Access>"""
    return f"""                <Access Scope="LiteralConstant" UId="{uid}">
                  <Constant>
                    <ConstantType>{datatype}</ConstantType>
                    <ConstantValue>{value}</ConstantValue>
                  </Constant>
                </Access>"""

units = []
next_cu_id = 10

# Network 1: Xung khoi dong START de Reset bo dem
p1 = "\n".join([
    access_global(21, "SYS_RUN"),
    access_global(22, "START"),
    access_global(23, "EDGE_START"),
    access_global(24, "PULSE_START"),
    """                <Part Name="Contact" UId="25"><Negated Name="operand" /></Part>
                <Part Name="Contact" UId="26" />
                <Part Name="PBox" UId="27" />
                <Part Name="Coil" UId="28" />"""
])
w1 = """                <Wire UId="29"><Powerrail /><NameCon UId="25" Name="in" /></Wire>
                <Wire UId="30"><IdentCon UId="21" /><NameCon UId="25" Name="operand" /></Wire>
                <Wire UId="31"><NameCon UId="25" Name="out" /><NameCon UId="26" Name="in" /></Wire>
                <Wire UId="32"><IdentCon UId="22" /><NameCon UId="26" Name="operand" /></Wire>
                <Wire UId="33"><NameCon UId="26" Name="out" /><NameCon UId="27" Name="in" /></Wire>
                <Wire UId="34"><IdentCon UId="23" /><NameCon UId="27" Name="bit" /></Wire>
                <Wire UId="35"><NameCon UId="27" Name="out" /><NameCon UId="28" Name="in" /></Wire>
                <Wire UId="36"><IdentCon UId="24" /><NameCon UId="28" Name="operand" /></Wire>"""
u, next_cu_id = compile_unit(next_cu_id, "Network 1: Xung khoi dong START de Reset bo dem", p1, w1)
units.append(u)

# Network 2: Dem san pham mau xanh da day xuong hop (CTU_XANH multi-instance)
p2 = "\n".join([
    access_global(21, "DONE_XANH_5S"),
    access_global(22, "PULSE_START"),
    access_literal(23, "Int", "32767"),
    access_global(24, "COUNT_XANH"),
    """                <Part Name="Contact" UId="25" />
                <Part Name="CTU" Version="1.0" UId="26">
                  <Instance Scope="LocalVariable" UId="27">
                    <Component Name="CTU_XANH" />
                  </Instance>
                  <TemplateValue Name="value_type" Type="Type">Int</TemplateValue>
                </Part>"""
])
w2 = """                <Wire UId="28"><Powerrail /><NameCon UId="25" Name="in" /></Wire>
                <Wire UId="29"><IdentCon UId="21" /><NameCon UId="25" Name="operand" /></Wire>
                <Wire UId="30"><NameCon UId="25" Name="out" /><NameCon UId="26" Name="CU" /></Wire>
                <Wire UId="31"><IdentCon UId="22" /><NameCon UId="26" Name="R" /></Wire>
                <Wire UId="32"><IdentCon UId="23" /><NameCon UId="26" Name="PV" /></Wire>
                <Wire UId="33"><NameCon UId="26" Name="CV" /><IdentCon UId="24" /></Wire>"""
u, next_cu_id = compile_unit(next_cu_id, "Network 2: Dem san pham mau xanh da day xuong hop", p2, w2)
units.append(u)

# Network 3: Dem san pham mau do da day xuong hop (CTU_DO multi-instance)
p3 = "\n".join([
    access_global(21, "DONE_DO_5S"),
    access_global(22, "PULSE_START"),
    access_literal(23, "Int", "32767"),
    access_global(24, "COUNT_DO"),
    """                <Part Name="Contact" UId="25" />
                <Part Name="CTU" Version="1.0" UId="26">
                  <Instance Scope="LocalVariable" UId="27">
                    <Component Name="CTU_DO" />
                  </Instance>
                  <TemplateValue Name="value_type" Type="Type">Int</TemplateValue>
                </Part>"""
])
w3 = """                <Wire UId="28"><Powerrail /><NameCon UId="25" Name="in" /></Wire>
                <Wire UId="29"><IdentCon UId="21" /><NameCon UId="25" Name="operand" /></Wire>
                <Wire UId="30"><NameCon UId="25" Name="out" /><NameCon UId="26" Name="CU" /></Wire>
                <Wire UId="31"><IdentCon UId="22" /><NameCon UId="26" Name="R" /></Wire>
                <Wire UId="32"><IdentCon UId="23" /><NameCon UId="26" Name="PV" /></Wire>
                <Wire UId="33"><NameCon UId="26" Name="CV" /><IdentCon UId="24" /></Wire>"""
u, next_cu_id = compile_unit(next_cu_id, "Network 3: Dem san pham mau do da day xuong hop", p3, w3)
units.append(u)

# Network 4: Tinh chenh lech Xanh - Do & kiem tra dieu kien dung >= 4
p4 = "\n".join([
    access_global(21, "COUNT_XANH"),
    access_global(22, "COUNT_DO"),
    access_global(23, "HIEU_XANH_DO"),
    access_global(38, "HIEU_XANH_DO"),
    access_literal(24, "Int", "4"),
    access_global(25, "DUNG_CHENH_LECH"),
    """                <Part Name="Sub" UId="26" DisabledENO="true">
                  <TemplateValue Name="SrcType" Type="Type">Int</TemplateValue>
                </Part>
                <Part Name="Ge" UId="27">
                  <TemplateValue Name="SrcType" Type="Type">Int</TemplateValue>
                </Part>
                <Part Name="Coil" UId="28" />"""
])
w4 = """                <Wire UId="29"><Powerrail /><NameCon UId="26" Name="en" /></Wire>
                <Wire UId="30"><IdentCon UId="21" /><NameCon UId="26" Name="in1" /></Wire>
                <Wire UId="31"><IdentCon UId="22" /><NameCon UId="26" Name="in2" /></Wire>
                <Wire UId="32"><NameCon UId="26" Name="out" /><IdentCon UId="23" /></Wire>
                <Wire UId="33"><NameCon UId="26" Name="eno" /><NameCon UId="27" Name="pre" /></Wire>
                <Wire UId="34"><IdentCon UId="38" /><NameCon UId="27" Name="in1" /></Wire>
                <Wire UId="35"><IdentCon UId="24" /><NameCon UId="27" Name="in2" /></Wire>
                <Wire UId="36"><NameCon UId="27" Name="out" /><NameCon UId="28" Name="in" /></Wire>
                <Wire UId="37"><IdentCon UId="25" /><NameCon UId="28" Name="operand" /></Wire>"""
u, next_cu_id = compile_unit(next_cu_id, "Network 4: Kiem tra chenh lech Xanh - Do >= 4 de dung he thong", p4, w4)
units.append(u)

# Network 5: Khoi dong / Dung toan bo he thong (mach tu giu)
p5 = "\n".join([
    access_global(21, "START"),
    access_global(22, "SYS_RUN"),
    access_global(42, "SYS_RUN"),
    access_global(23, "STOP"),
    access_global(24, "DUNG_CHENH_LECH"),
    """                <Part Name="Contact" UId="25" />
                <Part Name="Contact" UId="26" />
                <Part Name="O" UId="27">
                  <TemplateValue Name="Card" Type="Cardinality">2</TemplateValue>
                </Part>
                <Part Name="Contact" UId="28"><Negated Name="operand" /></Part>
                <Part Name="Contact" UId="29"><Negated Name="operand" /></Part>
                <Part Name="Coil" UId="30" />"""
])
w5 = """                <Wire UId="31"><Powerrail /><NameCon UId="25" Name="in" /><NameCon UId="26" Name="in" /></Wire>
                <Wire UId="32"><IdentCon UId="21" /><NameCon UId="25" Name="operand" /></Wire>
                <Wire UId="33"><IdentCon UId="22" /><NameCon UId="26" Name="operand" /></Wire>
                <Wire UId="34"><NameCon UId="25" Name="out" /><NameCon UId="27" Name="in1" /></Wire>
                <Wire UId="35"><NameCon UId="26" Name="out" /><NameCon UId="27" Name="in2" /></Wire>
                <Wire UId="36"><NameCon UId="27" Name="out" /><NameCon UId="28" Name="in" /></Wire>
                <Wire UId="37"><IdentCon UId="23" /><NameCon UId="28" Name="operand" /></Wire>
                <Wire UId="38"><NameCon UId="28" Name="out" /><NameCon UId="29" Name="in" /></Wire>
                <Wire UId="39"><IdentCon UId="24" /><NameCon UId="29" Name="operand" /></Wire>
                <Wire UId="40"><NameCon UId="29" Name="out" /><NameCon UId="30" Name="in" /></Wire>
                <Wire UId="41"><IdentCon UId="42" /><NameCon UId="30" Name="operand" /></Wire>"""
u, next_cu_id = compile_unit(next_cu_id, "Network 5: Khoi dong / Dung toan bo he thong (Mach tu giu)", p5, w5)
units.append(u)

# Network 6a: Phat hien san pham xanh
p6a = "\n".join([
    access_global(21, "SYS_RUN"),
    access_global(22, "CB_XANH"),
    access_global(23, "EDGE_XANH"),
    access_global(24, "PULSE_XANH"),
    """                <Part Name="Contact" UId="25" />
                <Part Name="Contact" UId="26" />
                <Part Name="PBox" UId="27" />
                <Part Name="Coil" UId="28" />"""
])
w6a = """                <Wire UId="29"><Powerrail /><NameCon UId="25" Name="in" /></Wire>
                <Wire UId="30"><IdentCon UId="21" /><NameCon UId="25" Name="operand" /></Wire>
                <Wire UId="31"><NameCon UId="25" Name="out" /><NameCon UId="26" Name="in" /></Wire>
                <Wire UId="32"><IdentCon UId="22" /><NameCon UId="26" Name="operand" /></Wire>
                <Wire UId="33"><NameCon UId="26" Name="out" /><NameCon UId="27" Name="in" /></Wire>
                <Wire UId="34"><IdentCon UId="23" /><NameCon UId="27" Name="bit" /></Wire>
                <Wire UId="35"><NameCon UId="27" Name="out" /><NameCon UId="28" Name="in" /></Wire>
                <Wire UId="36"><IdentCon UId="24" /><NameCon UId="28" Name="operand" /></Wire>"""
u, next_cu_id = compile_unit(next_cu_id, "Network 6a: Phat hien canh len cam bien mau xanh", p6a, w6a)
units.append(u)

# Network 6b: Chu trinh san pham mau xanh
p6b = "\n".join([
    access_global(21, "PULSE_XANH"),
    access_global(22, "CHU_TRINH_XANH"),
    access_global(62, "CHU_TRINH_XANH"),
    access_global(63, "CHU_TRINH_XANH"),
    access_global(23, "SYS_RUN"),
    access_global(24, "DONE_XANH_5S"),
    access_global(64, "DONE_XANH_5S"),
    access_literal(25, "Time", "T#5S"),
    access_literal(26, "Time", "T#3S"),
    access_global(27, "DONE_XL1_3S"),
    access_global(65, "DONE_XL1_3S"),
    access_global(28, "XILANH_1"),
    """                <Part Name="Contact" UId="29" />
                <Part Name="Contact" UId="30" />
                <Part Name="O" UId="31">
                  <TemplateValue Name="Card" Type="Cardinality">2</TemplateValue>
                </Part>
                <Part Name="Contact" UId="32" />
                <Part Name="Contact" UId="33"><Negated Name="operand" /></Part>
                <Part Name="Coil" UId="34" />
                <Part Name="TON" Version="1.0" UId="35">
                  <Instance Scope="LocalVariable" UId="36">
                    <Component Name="TON_XANH_5S" />
                  </Instance>
                  <TemplateValue Name="time_type" Type="Type">Time</TemplateValue>
                </Part>
                <Part Name="TON" Version="1.0" UId="37">
                  <Instance Scope="LocalVariable" UId="38">
                    <Component Name="TON_XL1_3S" />
                  </Instance>
                  <TemplateValue Name="time_type" Type="Type">Time</TemplateValue>
                </Part>
                <Part Name="Contact" UId="39" />
                <Part Name="Contact" UId="40"><Negated Name="operand" /></Part>
                <Part Name="Coil" UId="41" />"""
])
w6b = """                <Wire UId="42"><Powerrail /><NameCon UId="29" Name="in" /><NameCon UId="30" Name="in" /><NameCon UId="39" Name="in" /></Wire>
                <Wire UId="43"><IdentCon UId="21" /><NameCon UId="29" Name="operand" /></Wire>
                <Wire UId="44"><IdentCon UId="22" /><NameCon UId="30" Name="operand" /></Wire>
                <Wire UId="45"><NameCon UId="29" Name="out" /><NameCon UId="31" Name="in1" /></Wire>
                <Wire UId="46"><NameCon UId="30" Name="out" /><NameCon UId="31" Name="in2" /></Wire>
                <Wire UId="47"><NameCon UId="31" Name="out" /><NameCon UId="32" Name="in" /></Wire>
                <Wire UId="48"><IdentCon UId="23" /><NameCon UId="32" Name="operand" /></Wire>
                <Wire UId="49"><NameCon UId="32" Name="out" /><NameCon UId="33" Name="in" /></Wire>
                <Wire UId="50"><IdentCon UId="24" /><NameCon UId="33" Name="operand" /></Wire>
                <Wire UId="51"><NameCon UId="33" Name="out" /><NameCon UId="34" Name="in" /><NameCon UId="35" Name="IN" /><NameCon UId="37" Name="IN" /></Wire>
                <Wire UId="52"><IdentCon UId="62" /><NameCon UId="34" Name="operand" /></Wire>
                <Wire UId="53"><IdentCon UId="25" /><NameCon UId="35" Name="PT" /></Wire>
                <Wire UId="54"><NameCon UId="35" Name="Q" /><IdentCon UId="64" /></Wire>
                <Wire UId="55"><IdentCon UId="26" /><NameCon UId="37" Name="PT" /></Wire>
                <Wire UId="56"><NameCon UId="37" Name="Q" /><IdentCon UId="27" /></Wire>
                <Wire UId="57"><IdentCon UId="63" /><NameCon UId="39" Name="operand" /></Wire>
                <Wire UId="58"><NameCon UId="39" Name="out" /><NameCon UId="40" Name="in" /></Wire>
                <Wire UId="59"><IdentCon UId="65" /><NameCon UId="40" Name="operand" /></Wire>
                <Wire UId="60"><NameCon UId="40" Name="out" /><NameCon UId="41" Name="in" /></Wire>
                <Wire UId="61"><IdentCon UId="28" /><NameCon UId="41" Name="operand" /></Wire>
                <Wire UId="66"><NameCon UId="35" Name="ET" /><OpenCon UId="68" /></Wire>
                <Wire UId="67"><NameCon UId="37" Name="ET" /><OpenCon UId="69" /></Wire>"""
u, next_cu_id = compile_unit(next_cu_id, "Network 6b: Chu trinh xu ly san pham mau xanh (5s dung bang tai, 3s day Xilanh 1)", p6b, w6b)
units.append(u)

# Network 7a: Phat hien san pham do
p7a = "\n".join([
    access_global(21, "SYS_RUN"),
    access_global(22, "CB_DO"),
    access_global(23, "EDGE_DO"),
    access_global(24, "PULSE_DO"),
    """                <Part Name="Contact" UId="25" />
                <Part Name="Contact" UId="26" />
                <Part Name="PBox" UId="27" />
                <Part Name="Coil" UId="28" />"""
])
w7a = """                <Wire UId="29"><Powerrail /><NameCon UId="25" Name="in" /></Wire>
                <Wire UId="30"><IdentCon UId="21" /><NameCon UId="25" Name="operand" /></Wire>
                <Wire UId="31"><NameCon UId="25" Name="out" /><NameCon UId="26" Name="in" /></Wire>
                <Wire UId="32"><IdentCon UId="22" /><NameCon UId="26" Name="operand" /></Wire>
                <Wire UId="33"><NameCon UId="26" Name="out" /><NameCon UId="27" Name="in" /></Wire>
                <Wire UId="34"><IdentCon UId="23" /><NameCon UId="27" Name="bit" /></Wire>
                <Wire UId="35"><NameCon UId="27" Name="out" /><NameCon UId="28" Name="in" /></Wire>
                <Wire UId="36"><IdentCon UId="24" /><NameCon UId="28" Name="operand" /></Wire>"""
u, next_cu_id = compile_unit(next_cu_id, "Network 7a: Phat hien canh len cam bien mau do", p7a, w7a)
units.append(u)

# Network 7b: Chu trinh san pham mau do
p7b = "\n".join([
    access_global(21, "PULSE_DO"),
    access_global(22, "CHU_TRINH_DO"),
    access_global(62, "CHU_TRINH_DO"),
    access_global(63, "CHU_TRINH_DO"),
    access_global(23, "SYS_RUN"),
    access_global(24, "DONE_DO_5S"),
    access_global(64, "DONE_DO_5S"),
    access_literal(25, "Time", "T#5S"),
    access_literal(26, "Time", "T#3S"),
    access_global(27, "DONE_XL2_3S"),
    access_global(65, "DONE_XL2_3S"),
    access_global(28, "XILANH_2"),
    """                <Part Name="Contact" UId="29" />
                <Part Name="Contact" UId="30" />
                <Part Name="O" UId="31">
                  <TemplateValue Name="Card" Type="Cardinality">2</TemplateValue>
                </Part>
                <Part Name="Contact" UId="32" />
                <Part Name="Contact" UId="33"><Negated Name="operand" /></Part>
                <Part Name="Coil" UId="34" />
                <Part Name="TON" Version="1.0" UId="35">
                  <Instance Scope="LocalVariable" UId="36">
                    <Component Name="TON_DO_5S" />
                  </Instance>
                  <TemplateValue Name="time_type" Type="Type">Time</TemplateValue>
                </Part>
                <Part Name="TON" Version="1.0" UId="37">
                  <Instance Scope="LocalVariable" UId="38">
                    <Component Name="TON_XL2_3S" />
                  </Instance>
                  <TemplateValue Name="time_type" Type="Type">Time</TemplateValue>
                </Part>
                <Part Name="Contact" UId="39" />
                <Part Name="Contact" UId="40"><Negated Name="operand" /></Part>
                <Part Name="Coil" UId="41" />"""
])
w7b = """                <Wire UId="42"><Powerrail /><NameCon UId="29" Name="in" /><NameCon UId="30" Name="in" /><NameCon UId="39" Name="in" /></Wire>
                <Wire UId="43"><IdentCon UId="21" /><NameCon UId="29" Name="operand" /></Wire>
                <Wire UId="44"><IdentCon UId="22" /><NameCon UId="30" Name="operand" /></Wire>
                <Wire UId="45"><NameCon UId="29" Name="out" /><NameCon UId="31" Name="in1" /></Wire>
                <Wire UId="46"><NameCon UId="30" Name="out" /><NameCon UId="31" Name="in2" /></Wire>
                <Wire UId="47"><NameCon UId="31" Name="out" /><NameCon UId="32" Name="in" /></Wire>
                <Wire UId="48"><IdentCon UId="23" /><NameCon UId="32" Name="operand" /></Wire>
                <Wire UId="49"><NameCon UId="32" Name="out" /><NameCon UId="33" Name="in" /></Wire>
                <Wire UId="50"><IdentCon UId="24" /><NameCon UId="33" Name="operand" /></Wire>
                <Wire UId="51"><NameCon UId="33" Name="out" /><NameCon UId="34" Name="in" /><NameCon UId="35" Name="IN" /><NameCon UId="37" Name="IN" /></Wire>
                <Wire UId="52"><IdentCon UId="62" /><NameCon UId="34" Name="operand" /></Wire>
                <Wire UId="53"><IdentCon UId="25" /><NameCon UId="35" Name="PT" /></Wire>
                <Wire UId="54"><NameCon UId="35" Name="Q" /><IdentCon UId="64" /></Wire>
                <Wire UId="55"><IdentCon UId="26" /><NameCon UId="37" Name="PT" /></Wire>
                <Wire UId="56"><NameCon UId="37" Name="Q" /><IdentCon UId="27" /></Wire>
                <Wire UId="57"><IdentCon UId="63" /><NameCon UId="39" Name="operand" /></Wire>
                <Wire UId="58"><NameCon UId="39" Name="out" /><NameCon UId="40" Name="in" /></Wire>
                <Wire UId="59"><IdentCon UId="65" /><NameCon UId="40" Name="operand" /></Wire>
                <Wire UId="60"><NameCon UId="40" Name="out" /><NameCon UId="41" Name="in" /></Wire>
                <Wire UId="61"><IdentCon UId="28" /><NameCon UId="41" Name="operand" /></Wire>
                <Wire UId="66"><NameCon UId="35" Name="ET" /><OpenCon UId="68" /></Wire>
                <Wire UId="67"><NameCon UId="37" Name="ET" /><OpenCon UId="69" /></Wire>"""
u, next_cu_id = compile_unit(next_cu_id, "Network 7b: Chu trinh xu ly san pham mau do (5s dung bang tai, 3s day Xilanh 2)", p7b, w7b)
units.append(u)

# Network 8: Dieu khien dong co bang tai
p8 = "\n".join([
    access_global(21, "SYS_RUN"),
    access_global(22, "CHU_TRINH_XANH"),
    access_global(23, "CHU_TRINH_DO"),
    access_global(24, "BANG_TAI"),
    """                <Part Name="Contact" UId="25" />
                <Part Name="Contact" UId="26"><Negated Name="operand" /></Part>
                <Part Name="Contact" UId="27"><Negated Name="operand" /></Part>
                <Part Name="Coil" UId="28" />"""
])
w8 = """                <Wire UId="29"><Powerrail /><NameCon UId="25" Name="in" /></Wire>
                <Wire UId="30"><IdentCon UId="21" /><NameCon UId="25" Name="operand" /></Wire>
                <Wire UId="31"><NameCon UId="25" Name="out" /><NameCon UId="26" Name="in" /></Wire>
                <Wire UId="32"><IdentCon UId="22" /><NameCon UId="26" Name="operand" /></Wire>
                <Wire UId="33"><NameCon UId="26" Name="out" /><NameCon UId="27" Name="in" /></Wire>
                <Wire UId="34"><IdentCon UId="23" /><NameCon UId="27" Name="operand" /></Wire>
                <Wire UId="35"><NameCon UId="27" Name="out" /><NameCon UId="28" Name="in" /></Wire>
                <Wire UId="36"><IdentCon UId="24" /><NameCon UId="28" Name="operand" /></Wire>"""
u, next_cu_id = compile_unit(next_cu_id, "Network 8: Dieu khien dong co bang tai", p8, w8)
units.append(u)

fb_xml = f"""{DOC_HEADER}
  <SW.Blocks.FB ID="0">
    <AttributeList>
      <Interface><Sections xmlns="http://www.siemens.com/automation/Openness/SW/Interface/v5">
  <Section Name="Input" />
  <Section Name="Output" />
  <Section Name="InOut" />
  <Section Name="Static">
    <Member Name="TON_XANH_5S" Datatype="TON_TIME" Version="1.0" />
    <Member Name="TON_XL1_3S" Datatype="TON_TIME" Version="1.0" />
    <Member Name="TON_DO_5S" Datatype="TON_TIME" Version="1.0" />
    <Member Name="TON_XL2_3S" Datatype="TON_TIME" Version="1.0" />
    <Member Name="CTU_XANH" Datatype="CTU_INT" Version="1.0" />
    <Member Name="CTU_DO" Datatype="CTU_INT" Version="1.0" />
  </Section>
  <Section Name="Temp" />
  <Section Name="Constant" />
</Sections></Interface>
      <Name>FB_PhanLoai</Name>
      <Number>1</Number>
      <ProgrammingLanguage>LAD</ProgrammingLanguage>
    </AttributeList>
    <ObjectList>
{chr(10).join(units)}
      <MultilingualText ID="1" CompositionName="Comment">
        <ObjectList>
          <MultilingualTextItem ID="2" CompositionName="Items">
            <AttributeList>
              <Culture>en-US</Culture>
              <Text />
            </AttributeList>
          </MultilingualTextItem>
        </ObjectList>
      </MultilingualText>
      <MultilingualText ID="3" CompositionName="Title">
        <ObjectList>
          <MultilingualTextItem ID="4" CompositionName="Items">
            <AttributeList>
              <Culture>en-US</Culture>
              <Text>Project 7: Phan loai san pham</Text>
            </AttributeList>
          </MultilingualTextItem>
        </ObjectList>
      </MultilingualText>
    </ObjectList>
  </SW.Blocks.FB>
</Document>
"""

with open(os.path.join(OUT_DIR, "FB_PhanLoai.xml"), "w", encoding="utf-8") as f:
    f.write(fb_xml)

fb_db_xml = f"""{DOC_HEADER}
  <SW.Blocks.InstanceDB ID="0">
    <AttributeList>
      <InstanceOfName>FB_PhanLoai</InstanceOfName>
      <InstanceOfType>FB</InstanceOfType>
      <Name>FB_PhanLoai_DB</Name>
      <Number>1</Number>
      <ProgrammingLanguage>DB</ProgrammingLanguage>
    </AttributeList>
    <ObjectList>
      <MultilingualText ID="1" CompositionName="Comment">
        <ObjectList>
          <MultilingualTextItem ID="2" CompositionName="Items">
            <AttributeList>
              <Culture>en-US</Culture>
              <Text />
            </AttributeList>
          </MultilingualTextItem>
        </ObjectList>
      </MultilingualText>
      <MultilingualText ID="3" CompositionName="Title">
        <ObjectList>
          <MultilingualTextItem ID="4" CompositionName="Items">
            <AttributeList>
              <Culture>en-US</Culture>
              <Text />
            </AttributeList>
          </MultilingualTextItem>
        </ObjectList>
      </MultilingualText>
    </ObjectList>
  </SW.Blocks.InstanceDB>
</Document>
"""

with open(os.path.join(OUT_DIR, "FB_PhanLoai_DB.xml"), "w", encoding="utf-8") as f:
    f.write(fb_db_xml)

main_p = """                <Call UId="21">
                  <CallInfo Name="FB_PhanLoai" BlockType="FB">
                    <Instance Scope="GlobalVariable" UId="22">
                      <Component Name="FB_PhanLoai_DB" />
                    </Instance>
                  </CallInfo>
                </Call>"""
main_w = """                <Wire UId="23"><Powerrail /><NameCon UId="21" Name="en" /></Wire>"""
main_cu, _ = compile_unit(10, "Goi chuong trinh Phan loai san pham", main_p, main_w)

main_xml = f"""{DOC_HEADER}
  <SW.Blocks.OB ID="0">
    <AttributeList>
      <Name>Main</Name>
      <Number>1</Number>
      <ProgrammingLanguage>LAD</ProgrammingLanguage>
      <SecondaryType>ProgramCycle</SecondaryType>
    </AttributeList>
    <ObjectList>
{main_cu}
      <MultilingualText ID="1" CompositionName="Comment">
        <ObjectList>
          <MultilingualTextItem ID="2" CompositionName="Items">
            <AttributeList>
              <Culture>en-US</Culture>
              <Text />
            </AttributeList>
          </MultilingualTextItem>
        </ObjectList>
      </MultilingualText>
      <MultilingualText ID="3" CompositionName="Title">
        <ObjectList>
          <MultilingualTextItem ID="4" CompositionName="Items">
            <AttributeList>
              <Culture>en-US</Culture>
              <Text>Main Program Sweep (Cycle)</Text>
            </AttributeList>
          </MultilingualTextItem>
        </ObjectList>
      </MultilingualText>
    </ObjectList>
  </SW.Blocks.OB>
</Document>
"""

with open(os.path.join(OUT_DIR, "Main.xml"), "w", encoding="utf-8") as f:
    f.write(main_xml)

print("Generated FB_PhanLoai.xml, FB_PhanLoai_DB.xml, and Main.xml")
