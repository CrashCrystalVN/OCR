import os
from xml.sax.saxutils import escape

OUT_DIR = r"C:\Users\huy83\Downloads\OCR\TIA_Projects\scripts\xml_blocks_p6"
os.makedirs(OUT_DIR, exist_ok=True)

DOC_HEADER = """<?xml version="1.0" encoding="utf-8"?>
<Document>
  <Engineering version="V17" />
  <DocumentInfo>
    <Created>2026-12-10T21:15:00Z</Created>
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
u, next_cu_id = compile_unit(next_cu_id, "Network 1: Xung khoi dong START de Reset bo dem xe", p1, w1)
units.append(u)

# Network 2: Khoi dong / Dung he thong (mach tu giu)
p2 = "\n".join([
    access_global(21, "START"),
    access_global(22, "SYS_RUN"),
    access_global(23, "SYS_RUN"),
    access_global(24, "STOP"),
    """                <Part Name="Contact" UId="25" />
                <Part Name="Contact" UId="26" />
                <Part Name="O" UId="27">
                  <TemplateValue Name="Card" Type="Cardinality">2</TemplateValue>
                </Part>
                <Part Name="Contact" UId="28"><Negated Name="operand" /></Part>
                <Part Name="Coil" UId="29" />"""
])
w2 = """                <Wire UId="30"><Powerrail /><NameCon UId="25" Name="in" /><NameCon UId="26" Name="in" /></Wire>
                <Wire UId="31"><IdentCon UId="21" /><NameCon UId="25" Name="operand" /></Wire>
                <Wire UId="32"><IdentCon UId="22" /><NameCon UId="26" Name="operand" /></Wire>
                <Wire UId="33"><NameCon UId="25" Name="out" /><NameCon UId="27" Name="in1" /></Wire>
                <Wire UId="34"><NameCon UId="26" Name="out" /><NameCon UId="27" Name="in2" /></Wire>
                <Wire UId="35"><NameCon UId="27" Name="out" /><NameCon UId="28" Name="in" /></Wire>
                <Wire UId="36"><IdentCon UId="24" /><NameCon UId="28" Name="operand" /></Wire>
                <Wire UId="37"><NameCon UId="28" Name="out" /><NameCon UId="29" Name="in" /></Wire>
                <Wire UId="38"><IdentCon UId="23" /><NameCon UId="29" Name="operand" /></Wire>"""
u, next_cu_id = compile_unit(next_cu_id, "Network 2: Khoi dong / Dung he thong (Mach tu giu)", p2, w2)
units.append(u)

# Network 3a: Phat hien xe da di qua CBV2 (canh xuong CBV2 -> PULSE_XE_VAO)
p3a = "\n".join([
    access_global(21, "SYS_RUN"),
    access_global(22, "CBV2"),
    access_global(23, "EDGE_CBV2_NEG"),
    access_global(24, "PULSE_XE_VAO"),
    """                <Part Name="Contact" UId="25" />
                <Part Name="Contact" UId="26" />
                <Part Name="NBox" UId="27" />
                <Part Name="Coil" UId="28" />"""
])
w3a = """                <Wire UId="29"><Powerrail /><NameCon UId="25" Name="in" /></Wire>
                <Wire UId="30"><IdentCon UId="21" /><NameCon UId="25" Name="operand" /></Wire>
                <Wire UId="31"><NameCon UId="25" Name="out" /><NameCon UId="26" Name="in" /></Wire>
                <Wire UId="32"><IdentCon UId="22" /><NameCon UId="26" Name="operand" /></Wire>
                <Wire UId="33"><NameCon UId="26" Name="out" /><NameCon UId="27" Name="in" /></Wire>
                <Wire UId="34"><IdentCon UId="23" /><NameCon UId="27" Name="bit" /></Wire>
                <Wire UId="35"><NameCon UId="27" Name="out" /><NameCon UId="28" Name="in" /></Wire>
                <Wire UId="36"><IdentCon UId="24" /><NameCon UId="28" Name="operand" /></Wire>"""
u, next_cu_id = compile_unit(next_cu_id, "Network 3a: Phat hien xe da qua CBV2 (canh xuong)", p3a, w3a)
units.append(u)

# Network 3b: Phat hien xe da di qua CBR2 (canh xuong CBR2 -> PULSE_XE_RA)
p3b = "\n".join([
    access_global(21, "SYS_RUN"),
    access_global(22, "CBR2"),
    access_global(23, "EDGE_CBR2_NEG"),
    access_global(24, "PULSE_XE_RA"),
    """                <Part Name="Contact" UId="25" />
                <Part Name="Contact" UId="26" />
                <Part Name="NBox" UId="27" />
                <Part Name="Coil" UId="28" />"""
])
w3b = """                <Wire UId="29"><Powerrail /><NameCon UId="25" Name="in" /></Wire>
                <Wire UId="30"><IdentCon UId="21" /><NameCon UId="25" Name="operand" /></Wire>
                <Wire UId="31"><NameCon UId="25" Name="out" /><NameCon UId="26" Name="in" /></Wire>
                <Wire UId="32"><IdentCon UId="22" /><NameCon UId="26" Name="operand" /></Wire>
                <Wire UId="33"><NameCon UId="26" Name="out" /><NameCon UId="27" Name="in" /></Wire>
                <Wire UId="34"><IdentCon UId="23" /><NameCon UId="27" Name="bit" /></Wire>
                <Wire UId="35"><NameCon UId="27" Name="out" /><NameCon UId="28" Name="in" /></Wire>
                <Wire UId="36"><IdentCon UId="24" /><NameCon UId="28" Name="operand" /></Wire>"""
u, next_cu_id = compile_unit(next_cu_id, "Network 3b: Phat hien xe da qua CBR2 (canh xuong)", p3b, w3b)
units.append(u)

# Network 4: Bo dem CTUD dem so xe trong bai (PV = 7 -> FULL)
p4 = "\n".join([
    access_global(21, "PULSE_XE_VAO"),
    access_global(22, "PULSE_XE_RA"),
    access_global(23, "PULSE_START"),
    access_literal(24, "Bool", "false"),
    access_literal(25, "Int", "7"),
    access_global(26, "FULL"),
    access_global(27, "SO_XE"),
    """                <Part Name="Contact" UId="28" />
                <Part Name="CTUD" Version="1.0" UId="29">
                  <Instance Scope="LocalVariable" UId="30">
                    <Component Name="CTUD_XE" />
                  </Instance>
                  <TemplateValue Name="value_type" Type="Type">Int</TemplateValue>
                </Part>
                <Part Name="Coil" UId="31" />"""
])
w4 = """                <Wire UId="32"><Powerrail /><NameCon UId="28" Name="in" /></Wire>
                <Wire UId="33"><IdentCon UId="21" /><NameCon UId="28" Name="operand" /></Wire>
                <Wire UId="34"><NameCon UId="28" Name="out" /><NameCon UId="29" Name="CU" /></Wire>
                <Wire UId="35"><IdentCon UId="22" /><NameCon UId="29" Name="CD" /></Wire>
                <Wire UId="36"><IdentCon UId="23" /><NameCon UId="29" Name="R" /></Wire>
                <Wire UId="37"><IdentCon UId="24" /><NameCon UId="29" Name="LD" /></Wire>
                <Wire UId="38"><IdentCon UId="25" /><NameCon UId="29" Name="PV" /></Wire>
                <Wire UId="39"><NameCon UId="29" Name="QU" /><NameCon UId="31" Name="in" /></Wire>
                <Wire UId="40"><IdentCon UId="26" /><NameCon UId="31" Name="operand" /></Wire>
                <Wire UId="41"><NameCon UId="29" Name="QD" /><OpenCon UId="43" /></Wire>
                <Wire UId="42"><NameCon UId="29" Name="CV" /><IdentCon UId="27" /></Wire>"""
u, next_cu_id = compile_unit(next_cu_id, "Network 4: Dem so xe trong bai (CTUD, PV=7 -> Den FULL)", p4, w4)
units.append(u)

# Network 5: Dieu khien mo cong vao (DCV_MO)
p5 = "\n".join([
    access_global(21, "CBV1"),
    access_global(22, "FULL"),
    access_global(23, "DCV_MO"),
    access_global(24, "DCV_MO"),
    access_global(25, "SYS_RUN"),
    access_global(26, "CTHTV_T"),
    access_global(27, "VAO_WAIT_2S"),
    access_global(28, "DCV_DONG"),
    """                <Part Name="Contact" UId="29" />
                <Part Name="Contact" UId="30"><Negated Name="operand" /></Part>
                <Part Name="Contact" UId="31" />
                <Part Name="O" UId="32">
                  <TemplateValue Name="Card" Type="Cardinality">2</TemplateValue>
                </Part>
                <Part Name="Contact" UId="33" />
                <Part Name="Contact" UId="34"><Negated Name="operand" /></Part>
                <Part Name="Contact" UId="35"><Negated Name="operand" /></Part>
                <Part Name="Contact" UId="36"><Negated Name="operand" /></Part>
                <Part Name="Coil" UId="37" />"""
])
w5 = """                <Wire UId="38"><Powerrail /><NameCon UId="29" Name="in" /><NameCon UId="31" Name="in" /></Wire>
                <Wire UId="39"><IdentCon UId="21" /><NameCon UId="29" Name="operand" /></Wire>
                <Wire UId="40"><NameCon UId="29" Name="out" /><NameCon UId="30" Name="in" /></Wire>
                <Wire UId="41"><IdentCon UId="22" /><NameCon UId="30" Name="operand" /></Wire>
                <Wire UId="42"><NameCon UId="30" Name="out" /><NameCon UId="32" Name="in1" /></Wire>
                <Wire UId="43"><IdentCon UId="23" /><NameCon UId="31" Name="operand" /></Wire>
                <Wire UId="44"><NameCon UId="31" Name="out" /><NameCon UId="32" Name="in2" /></Wire>
                <Wire UId="45"><NameCon UId="32" Name="out" /><NameCon UId="33" Name="in" /></Wire>
                <Wire UId="46"><IdentCon UId="25" /><NameCon UId="33" Name="operand" /></Wire>
                <Wire UId="47"><NameCon UId="33" Name="out" /><NameCon UId="34" Name="in" /></Wire>
                <Wire UId="48"><IdentCon UId="26" /><NameCon UId="34" Name="operand" /></Wire>
                <Wire UId="49"><NameCon UId="34" Name="out" /><NameCon UId="35" Name="in" /></Wire>
                <Wire UId="50"><IdentCon UId="27" /><NameCon UId="35" Name="operand" /></Wire>
                <Wire UId="51"><NameCon UId="35" Name="out" /><NameCon UId="36" Name="in" /></Wire>
                <Wire UId="52"><IdentCon UId="28" /><NameCon UId="36" Name="operand" /></Wire>
                <Wire UId="53"><NameCon UId="36" Name="out" /><NameCon UId="37" Name="in" /></Wire>
                <Wire UId="54"><IdentCon UId="24" /><NameCon UId="37" Name="operand" /></Wire>"""
u, next_cu_id = compile_unit(next_cu_id, "Network 5: Mo cong vao khi co CBV1 va chua FULL", p5, w5)
units.append(u)

# Network 6: Cho 2s sau khi qua CBV2 roi dong cong vao (DCV_DONG)
p6 = "\n".join([
    access_global(21, "PULSE_XE_VAO"),
    access_global(22, "VAO_WAIT_2S"),
    access_global(23, "VAO_WAIT_2S"),
    access_global(24, "SYS_RUN"),
    access_global(25, "CTHTV_D"),
    access_global(26, "CTHTV_D"),
    access_literal(27, "Time", "T#2s"),
    access_global(28, "DONE_VAO_2S"),
    access_global(29, "DONE_VAO_2S"),
    access_global(30, "DCV_MO"),
    access_global(31, "DCV_DONG"),
    """                <Part Name="Contact" UId="32" />
                <Part Name="Contact" UId="33" />
                <Part Name="O" UId="34">
                  <TemplateValue Name="Card" Type="Cardinality">2</TemplateValue>
                </Part>
                <Part Name="Contact" UId="35" />
                <Part Name="Contact" UId="36"><Negated Name="operand" /></Part>
                <Part Name="Coil" UId="37" />
                <Part Name="TON" Version="1.0" UId="38">
                  <Instance Scope="LocalVariable" UId="39">
                    <Component Name="TON_VAO_2S" />
                  </Instance>
                  <TemplateValue Name="time_type" Type="Type">Time</TemplateValue>
                </Part>
                <Part Name="Contact" UId="40" />
                <Part Name="Contact" UId="41"><Negated Name="operand" /></Part>
                <Part Name="Contact" UId="42"><Negated Name="operand" /></Part>
                <Part Name="Coil" UId="43" />"""
])
w6 = """                <Wire UId="44"><Powerrail /><NameCon UId="32" Name="in" /><NameCon UId="33" Name="in" /><NameCon UId="40" Name="in" /></Wire>
                <Wire UId="45"><IdentCon UId="21" /><NameCon UId="32" Name="operand" /></Wire>
                <Wire UId="46"><IdentCon UId="22" /><NameCon UId="33" Name="operand" /></Wire>
                <Wire UId="47"><NameCon UId="32" Name="out" /><NameCon UId="34" Name="in1" /></Wire>
                <Wire UId="48"><NameCon UId="33" Name="out" /><NameCon UId="34" Name="in2" /></Wire>
                <Wire UId="49"><NameCon UId="34" Name="out" /><NameCon UId="35" Name="in" /></Wire>
                <Wire UId="50"><IdentCon UId="24" /><NameCon UId="35" Name="operand" /></Wire>
                <Wire UId="51"><NameCon UId="35" Name="out" /><NameCon UId="36" Name="in" /></Wire>
                <Wire UId="52"><IdentCon UId="25" /><NameCon UId="36" Name="operand" /></Wire>
                <Wire UId="53"><NameCon UId="36" Name="out" /><NameCon UId="37" Name="in" /><NameCon UId="38" Name="IN" /></Wire>
                <Wire UId="54"><IdentCon UId="23" /><NameCon UId="37" Name="operand" /></Wire>
                <Wire UId="55"><IdentCon UId="27" /><NameCon UId="38" Name="PT" /></Wire>
                <Wire UId="56"><NameCon UId="38" Name="Q" /><IdentCon UId="28" /></Wire>
                <Wire UId="57"><NameCon UId="38" Name="ET" /><OpenCon UId="65" /></Wire>
                <Wire UId="58"><IdentCon UId="29" /><NameCon UId="40" Name="operand" /></Wire>
                <Wire UId="59"><NameCon UId="40" Name="out" /><NameCon UId="41" Name="in" /></Wire>
                <Wire UId="60"><IdentCon UId="26" /><NameCon UId="41" Name="operand" /></Wire>
                <Wire UId="61"><NameCon UId="41" Name="out" /><NameCon UId="42" Name="in" /></Wire>
                <Wire UId="62"><IdentCon UId="30" /><NameCon UId="42" Name="operand" /></Wire>
                <Wire UId="63"><NameCon UId="42" Name="out" /><NameCon UId="43" Name="in" /></Wire>
                <Wire UId="64"><IdentCon UId="31" /><NameCon UId="43" Name="operand" /></Wire>"""
u, next_cu_id = compile_unit(next_cu_id, "Network 6: Cho 2s sau khi qua CBV2 roi dong cong vao (DCV_DONG)", p6, w6)
units.append(u)

# Network 7: Dieu khien mo cong ra (DCR_MO)
p7 = "\n".join([
    access_global(21, "CBR1"),
    access_global(22, "DCR_MO"),
    access_global(23, "DCR_MO"),
    access_global(24, "SYS_RUN"),
    access_global(25, "CTHTR_T"),
    access_global(26, "RA_WAIT_2S"),
    access_global(27, "DCR_DONG"),
    """                <Part Name="Contact" UId="28" />
                <Part Name="Contact" UId="29" />
                <Part Name="O" UId="30">
                  <TemplateValue Name="Card" Type="Cardinality">2</TemplateValue>
                </Part>
                <Part Name="Contact" UId="31" />
                <Part Name="Contact" UId="32"><Negated Name="operand" /></Part>
                <Part Name="Contact" UId="33"><Negated Name="operand" /></Part>
                <Part Name="Contact" UId="34"><Negated Name="operand" /></Part>
                <Part Name="Coil" UId="35" />"""
])
w7 = """                <Wire UId="36"><Powerrail /><NameCon UId="28" Name="in" /><NameCon UId="29" Name="in" /></Wire>
                <Wire UId="37"><IdentCon UId="21" /><NameCon UId="28" Name="operand" /></Wire>
                <Wire UId="38"><IdentCon UId="22" /><NameCon UId="29" Name="operand" /></Wire>
                <Wire UId="39"><NameCon UId="28" Name="out" /><NameCon UId="30" Name="in1" /></Wire>
                <Wire UId="40"><NameCon UId="29" Name="out" /><NameCon UId="30" Name="in2" /></Wire>
                <Wire UId="41"><NameCon UId="30" Name="out" /><NameCon UId="31" Name="in" /></Wire>
                <Wire UId="42"><IdentCon UId="24" /><NameCon UId="31" Name="operand" /></Wire>
                <Wire UId="43"><NameCon UId="31" Name="out" /><NameCon UId="32" Name="in" /></Wire>
                <Wire UId="44"><IdentCon UId="25" /><NameCon UId="32" Name="operand" /></Wire>
                <Wire UId="45"><NameCon UId="32" Name="out" /><NameCon UId="33" Name="in" /></Wire>
                <Wire UId="46"><IdentCon UId="26" /><NameCon UId="33" Name="operand" /></Wire>
                <Wire UId="47"><NameCon UId="33" Name="out" /><NameCon UId="34" Name="in" /></Wire>
                <Wire UId="48"><IdentCon UId="27" /><NameCon UId="34" Name="operand" /></Wire>
                <Wire UId="49"><NameCon UId="34" Name="out" /><NameCon UId="35" Name="in" /></Wire>
                <Wire UId="50"><IdentCon UId="23" /><NameCon UId="35" Name="operand" /></Wire>"""
u, next_cu_id = compile_unit(next_cu_id, "Network 7: Mo cong ra khi co CBR1", p7, w7)
units.append(u)

# Network 8: Cho 2s sau khi qua CBR2 roi dong cong ra (DCR_DONG)
p8 = "\n".join([
    access_global(21, "PULSE_XE_RA"),
    access_global(22, "RA_WAIT_2S"),
    access_global(23, "RA_WAIT_2S"),
    access_global(24, "SYS_RUN"),
    access_global(25, "CTHTR_D"),
    access_global(26, "CTHTR_D"),
    access_literal(27, "Time", "T#2s"),
    access_global(28, "DONE_RA_2S"),
    access_global(29, "DONE_RA_2S"),
    access_global(30, "DCR_MO"),
    access_global(31, "DCR_DONG"),
    """                <Part Name="Contact" UId="32" />
                <Part Name="Contact" UId="33" />
                <Part Name="O" UId="34">
                  <TemplateValue Name="Card" Type="Cardinality">2</TemplateValue>
                </Part>
                <Part Name="Contact" UId="35" />
                <Part Name="Contact" UId="36"><Negated Name="operand" /></Part>
                <Part Name="Coil" UId="37" />
                <Part Name="TON" Version="1.0" UId="38">
                  <Instance Scope="LocalVariable" UId="39">
                    <Component Name="TON_RA_2S" />
                  </Instance>
                  <TemplateValue Name="time_type" Type="Type">Time</TemplateValue>
                </Part>
                <Part Name="Contact" UId="40" />
                <Part Name="Contact" UId="41"><Negated Name="operand" /></Part>
                <Part Name="Contact" UId="42"><Negated Name="operand" /></Part>
                <Part Name="Coil" UId="43" />"""
])
w8 = """                <Wire UId="44"><Powerrail /><NameCon UId="32" Name="in" /><NameCon UId="33" Name="in" /><NameCon UId="40" Name="in" /></Wire>
                <Wire UId="45"><IdentCon UId="21" /><NameCon UId="32" Name="operand" /></Wire>
                <Wire UId="46"><IdentCon UId="22" /><NameCon UId="33" Name="operand" /></Wire>
                <Wire UId="47"><NameCon UId="32" Name="out" /><NameCon UId="34" Name="in1" /></Wire>
                <Wire UId="48"><NameCon UId="33" Name="out" /><NameCon UId="34" Name="in2" /></Wire>
                <Wire UId="49"><NameCon UId="34" Name="out" /><NameCon UId="35" Name="in" /></Wire>
                <Wire UId="50"><IdentCon UId="24" /><NameCon UId="35" Name="operand" /></Wire>
                <Wire UId="51"><NameCon UId="35" Name="out" /><NameCon UId="36" Name="in" /></Wire>
                <Wire UId="52"><IdentCon UId="25" /><NameCon UId="36" Name="operand" /></Wire>
                <Wire UId="53"><NameCon UId="36" Name="out" /><NameCon UId="37" Name="in" /><NameCon UId="38" Name="IN" /></Wire>
                <Wire UId="54"><IdentCon UId="23" /><NameCon UId="37" Name="operand" /></Wire>
                <Wire UId="55"><IdentCon UId="27" /><NameCon UId="38" Name="PT" /></Wire>
                <Wire UId="56"><NameCon UId="38" Name="Q" /><IdentCon UId="28" /></Wire>
                <Wire UId="57"><NameCon UId="38" Name="ET" /><OpenCon UId="65" /></Wire>
                <Wire UId="58"><IdentCon UId="29" /><NameCon UId="40" Name="operand" /></Wire>
                <Wire UId="59"><NameCon UId="40" Name="out" /><NameCon UId="41" Name="in" /></Wire>
                <Wire UId="60"><IdentCon UId="26" /><NameCon UId="41" Name="operand" /></Wire>
                <Wire UId="61"><NameCon UId="41" Name="out" /><NameCon UId="42" Name="in" /></Wire>
                <Wire UId="62"><IdentCon UId="30" /><NameCon UId="42" Name="operand" /></Wire>
                <Wire UId="63"><NameCon UId="42" Name="out" /><NameCon UId="43" Name="in" /></Wire>
                <Wire UId="64"><IdentCon UId="31" /><NameCon UId="43" Name="operand" /></Wire>"""
u, next_cu_id = compile_unit(next_cu_id, "Network 8: Cho 2s sau khi qua CBR2 roi dong cong ra (DCR_DONG)", p8, w8)
units.append(u)

fb_xml = f"""{DOC_HEADER}
  <SW.Blocks.FB ID="0">
    <AttributeList>
      <Interface><Sections xmlns="http://www.siemens.com/automation/Openness/SW/Interface/v5">
  <Section Name="Input" />
  <Section Name="Output" />
  <Section Name="InOut" />
  <Section Name="Static">
    <Member Name="TON_VAO_2S" Datatype="TON_TIME" Version="1.0" />
    <Member Name="TON_RA_2S" Datatype="TON_TIME" Version="1.0" />
    <Member Name="CTUD_XE" Datatype="CTUD_INT" Version="1.0" />
  </Section>
  <Section Name="Temp" />
  <Section Name="Constant" />
</Sections></Interface>
      <Name>FB_BaiDoXe</Name>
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
              <Text>Project 6: Bai do xe tu dong</Text>
            </AttributeList>
          </MultilingualTextItem>
        </ObjectList>
      </MultilingualText>
    </ObjectList>
  </SW.Blocks.FB>
</Document>
"""
with open(os.path.join(OUT_DIR, "FB_BaiDoXe.xml"), "w", encoding="utf-8") as f:
    f.write(fb_xml)

fb_db_xml = f"""{DOC_HEADER}
  <SW.Blocks.InstanceDB ID="0">
    <AttributeList>
      <InstanceOfName>FB_BaiDoXe</InstanceOfName>
      <InstanceOfType>FB</InstanceOfType>
      <Name>FB_BaiDoXe_DB</Name>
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
with open(os.path.join(OUT_DIR, "FB_BaiDoXe_DB.xml"), "w", encoding="utf-8") as f:
    f.write(fb_db_xml)

main_p = """                <Call UId="21">
                  <CallInfo Name="FB_BaiDoXe" BlockType="FB">
                    <Instance Scope="GlobalVariable" UId="22">
                      <Component Name="FB_BaiDoXe_DB" />
                    </Instance>
                  </CallInfo>
                </Call>"""
main_w = """                <Wire UId="23"><Powerrail /><NameCon UId="21" Name="en" /></Wire>"""
main_cu, _ = compile_unit(10, "Goi chuong trinh Bai do xe tu dong", main_p, main_w)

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

print("Generated FB_BaiDoXe.xml, FB_BaiDoXe_DB.xml, and Main.xml")
