import os
from xml.sax.saxutils import escape

OUT_DIR = r"C:\Users\huy83\Downloads\OCR\TIA_Projects\scripts\xml_blocks_p8"
os.makedirs(OUT_DIR, exist_ok=True)

DOC_HEADER = """<?xml version="1.0" encoding="utf-8"?>
<Document>
  <Engineering version="V17" />
  <DocumentInfo>
    <Created>2026-12-10T21:00:00Z</Created>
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

def access_time(uid: int, value: str) -> str:
    return f"""                <Access Scope="TypedConstant" UId="{uid}">
                  <Constant>
                    <ConstantValue>{value}</ConstantValue>
                  </Constant>
                </Access>"""

units = []
next_cu_id = 10

# Network 1: Chon che do AUTO (tu giu): (BTN_AUTO OR MODE_AUTO) AND SWITCH AND NOT BTN_MANUAL -> MODE_AUTO
p1 = "\n".join([
    access_global(21, "BTN_AUTO"),
    access_global(22, "MODE_AUTO"),
    access_global(23, "MODE_AUTO"),
    access_global(24, "SWITCH"),
    access_global(25, "BTN_MANUAL"),
    """                <Part Name="Contact" UId="26" />
                <Part Name="Contact" UId="27" />
                <Part Name="O" UId="28">
                  <TemplateValue Name="Card" Type="Cardinality">2</TemplateValue>
                </Part>
                <Part Name="Contact" UId="29" />
                <Part Name="Contact" UId="30"><Negated Name="operand" /></Part>
                <Part Name="Coil" UId="31" />"""
])
w1 = """                <Wire UId="32"><Powerrail /><NameCon UId="26" Name="in" /><NameCon UId="27" Name="in" /></Wire>
                <Wire UId="33"><IdentCon UId="21" /><NameCon UId="26" Name="operand" /></Wire>
                <Wire UId="34"><IdentCon UId="22" /><NameCon UId="27" Name="operand" /></Wire>
                <Wire UId="35"><NameCon UId="26" Name="out" /><NameCon UId="28" Name="in1" /></Wire>
                <Wire UId="36"><NameCon UId="27" Name="out" /><NameCon UId="28" Name="in2" /></Wire>
                <Wire UId="37"><NameCon UId="28" Name="out" /><NameCon UId="29" Name="in" /></Wire>
                <Wire UId="38"><IdentCon UId="24" /><NameCon UId="29" Name="operand" /></Wire>
                <Wire UId="39"><NameCon UId="29" Name="out" /><NameCon UId="30" Name="in" /></Wire>
                <Wire UId="40"><IdentCon UId="25" /><NameCon UId="30" Name="operand" /></Wire>
                <Wire UId="41"><NameCon UId="30" Name="out" /><NameCon UId="31" Name="in" /></Wire>
                <Wire UId="42"><IdentCon UId="23" /><NameCon UId="31" Name="operand" /></Wire>"""
u, next_cu_id = compile_unit(next_cu_id, "Network 1: Chon che do AUTO (tu giu khi SWITCH bat)", p1, w1)
units.append(u)

# Network 2: Phat hien canh len nut CAT o che do MANUAL
p2 = "\n".join([
    access_global(21, "SWITCH"),
    access_global(22, "MODE_AUTO"),
    access_global(23, "BTN_CAT"),
    access_global(24, "EDGE_CAT"),
    access_global(25, "PULSE_CAT"),
    """                <Part Name="Contact" UId="26" />
                <Part Name="Contact" UId="27"><Negated Name="operand" /></Part>
                <Part Name="Contact" UId="28" />
                <Part Name="PBox" UId="29" />
                <Part Name="Coil" UId="30" />"""
])
w2 = """                <Wire UId="31"><Powerrail /><NameCon UId="26" Name="in" /></Wire>
                <Wire UId="32"><IdentCon UId="21" /><NameCon UId="26" Name="operand" /></Wire>
                <Wire UId="33"><NameCon UId="26" Name="out" /><NameCon UId="27" Name="in" /></Wire>
                <Wire UId="34"><IdentCon UId="22" /><NameCon UId="27" Name="operand" /></Wire>
                <Wire UId="35"><NameCon UId="27" Name="out" /><NameCon UId="28" Name="in" /></Wire>
                <Wire UId="36"><IdentCon UId="23" /><NameCon UId="28" Name="operand" /></Wire>
                <Wire UId="37"><NameCon UId="28" Name="out" /><NameCon UId="29" Name="in" /></Wire>
                <Wire UId="38"><IdentCon UId="24" /><NameCon UId="29" Name="bit" /></Wire>
                <Wire UId="39"><NameCon UId="29" Name="out" /><NameCon UId="30" Name="in" /></Wire>
                <Wire UId="40"><IdentCon UId="25" /><NameCon UId="30" Name="operand" /></Wire>"""
u, next_cu_id = compile_unit(next_cu_id, "Network 2: Phat hien canh len nut CAT (che do MANUAL)", p2, w2)
units.append(u)

# Network 3: Chu trinh cat tay 3s (MANUAL_CUT_ACTIVE + TON_MAN_CUT_3S)
p3 = "\n".join([
    access_global(21, "PULSE_CAT"),
    access_global(22, "MANUAL_CUT_ACTIVE"),
    access_global(23, "MANUAL_CUT_ACTIVE"),
    access_global(24, "SWITCH"),
    access_global(25, "MODE_AUTO"),
    access_global(26, "DONE_MAN_CUT_3S"),
    access_global(27, "DONE_MAN_CUT_3S"),
    access_time(28, "T#3s"),
    """                <Part Name="Contact" UId="29" />
                <Part Name="Contact" UId="30" />
                <Part Name="O" UId="31">
                  <TemplateValue Name="Card" Type="Cardinality">2</TemplateValue>
                </Part>
                <Part Name="Contact" UId="32" />
                <Part Name="Contact" UId="33"><Negated Name="operand" /></Part>
                <Part Name="Contact" UId="34"><Negated Name="operand" /></Part>
                <Part Name="Coil" UId="35" />
                <Part Name="TON" Version="1.0" UId="36">
                  <Instance Scope="LocalVariable" UId="37">
                    <Component Name="TON_MAN_CUT_3S" />
                  </Instance>
                  <TemplateValue Name="time_type" Type="Type">Time</TemplateValue>
                </Part>"""
])
w3 = """                <Wire UId="38"><Powerrail /><NameCon UId="29" Name="in" /><NameCon UId="30" Name="in" /></Wire>
                <Wire UId="39"><IdentCon UId="21" /><NameCon UId="29" Name="operand" /></Wire>
                <Wire UId="40"><IdentCon UId="22" /><NameCon UId="30" Name="operand" /></Wire>
                <Wire UId="41"><NameCon UId="29" Name="out" /><NameCon UId="31" Name="in1" /></Wire>
                <Wire UId="42"><NameCon UId="30" Name="out" /><NameCon UId="31" Name="in2" /></Wire>
                <Wire UId="43"><NameCon UId="31" Name="out" /><NameCon UId="32" Name="in" /></Wire>
                <Wire UId="44"><IdentCon UId="24" /><NameCon UId="32" Name="operand" /></Wire>
                <Wire UId="45"><NameCon UId="32" Name="out" /><NameCon UId="33" Name="in" /></Wire>
                <Wire UId="46"><IdentCon UId="25" /><NameCon UId="33" Name="operand" /></Wire>
                <Wire UId="47"><NameCon UId="33" Name="out" /><NameCon UId="34" Name="in" /></Wire>
                <Wire UId="48"><IdentCon UId="26" /><NameCon UId="34" Name="operand" /></Wire>
                <Wire UId="49"><NameCon UId="34" Name="out" /><NameCon UId="35" Name="in" /><NameCon UId="36" Name="IN" /></Wire>
                <Wire UId="50"><IdentCon UId="23" /><NameCon UId="35" Name="operand" /></Wire>
                <Wire UId="51"><IdentCon UId="28" /><NameCon UId="36" Name="PT" /></Wire>
                <Wire UId="52"><NameCon UId="36" Name="Q" /><IdentCon UId="27" /></Wire>
                <Wire UId="53"><NameCon UId="36" Name="ET" /><OpenCon UId="54" /></Wire>"""
u, next_cu_id = compile_unit(next_cu_id, "Network 3: Chu trinh cat tay 3s", p3, w3)
units.append(u)

# Network 4: Pha chay 2m o che do AUTO (120 v/phut, 800 xung/vong -> 5093 xung -> 3183ms)
p4 = "\n".join([
    access_global(21, "MODE_AUTO"),
    access_global(22, "AUTO_CUT_PHASE"),
    access_time(23, "T#3183ms"),
    access_global(24, "DONE_AUTO_2M"),
    """                <Part Name="Contact" UId="25" />
                <Part Name="Contact" UId="26"><Negated Name="operand" /></Part>
                <Part Name="TON" Version="1.0" UId="27">
                  <Instance Scope="LocalVariable" UId="28">
                    <Component Name="TON_AUTO_2M" />
                  </Instance>
                  <TemplateValue Name="time_type" Type="Type">Time</TemplateValue>
                </Part>"""
])
w4 = """                <Wire UId="29"><Powerrail /><NameCon UId="25" Name="in" /></Wire>
                <Wire UId="30"><IdentCon UId="21" /><NameCon UId="25" Name="operand" /></Wire>
                <Wire UId="31"><NameCon UId="25" Name="out" /><NameCon UId="26" Name="in" /></Wire>
                <Wire UId="32"><IdentCon UId="22" /><NameCon UId="26" Name="operand" /></Wire>
                <Wire UId="33"><NameCon UId="26" Name="out" /><NameCon UId="27" Name="IN" /></Wire>
                <Wire UId="34"><IdentCon UId="23" /><NameCon UId="27" Name="PT" /></Wire>
                <Wire UId="35"><NameCon UId="27" Name="Q" /><IdentCon UId="24" /></Wire>
                <Wire UId="36"><NameCon UId="27" Name="ET" /><OpenCon UId="37" /></Wire>"""
u, next_cu_id = compile_unit(next_cu_id, "Network 4: Pha chay 2m che do AUTO (T#3183ms)", p4, w4)
units.append(u)

# Network 5: Pha dung cat 6s o che do AUTO
p5 = "\n".join([
    access_global(21, "DONE_AUTO_2M"),
    access_global(22, "AUTO_CUT_PHASE"),
    access_global(23, "AUTO_CUT_PHASE"),
    access_global(24, "MODE_AUTO"),
    access_global(25, "DONE_AUTO_6S"),
    access_global(26, "DONE_AUTO_6S"),
    access_time(27, "T#6s"),
    """                <Part Name="Contact" UId="28" />
                <Part Name="Contact" UId="29" />
                <Part Name="O" UId="30">
                  <TemplateValue Name="Card" Type="Cardinality">2</TemplateValue>
                </Part>
                <Part Name="Contact" UId="31" />
                <Part Name="Contact" UId="32"><Negated Name="operand" /></Part>
                <Part Name="Coil" UId="33" />
                <Part Name="TON" Version="1.0" UId="34">
                  <Instance Scope="LocalVariable" UId="35">
                    <Component Name="TON_AUTO_6S" />
                  </Instance>
                  <TemplateValue Name="time_type" Type="Type">Time</TemplateValue>
                </Part>"""
])
w5 = """                <Wire UId="36"><Powerrail /><NameCon UId="28" Name="in" /><NameCon UId="29" Name="in" /></Wire>
                <Wire UId="37"><IdentCon UId="21" /><NameCon UId="28" Name="operand" /></Wire>
                <Wire UId="38"><IdentCon UId="22" /><NameCon UId="29" Name="operand" /></Wire>
                <Wire UId="39"><NameCon UId="28" Name="out" /><NameCon UId="30" Name="in1" /></Wire>
                <Wire UId="40"><NameCon UId="29" Name="out" /><NameCon UId="30" Name="in2" /></Wire>
                <Wire UId="41"><NameCon UId="30" Name="out" /><NameCon UId="31" Name="in" /></Wire>
                <Wire UId="42"><IdentCon UId="24" /><NameCon UId="31" Name="operand" /></Wire>
                <Wire UId="43"><NameCon UId="31" Name="out" /><NameCon UId="32" Name="in" /></Wire>
                <Wire UId="44"><IdentCon UId="25" /><NameCon UId="32" Name="operand" /></Wire>
                <Wire UId="45"><NameCon UId="32" Name="out" /><NameCon UId="33" Name="in" /><NameCon UId="34" Name="IN" /></Wire>
                <Wire UId="46"><IdentCon UId="23" /><NameCon UId="33" Name="operand" /></Wire>
                <Wire UId="47"><IdentCon UId="27" /><NameCon UId="34" Name="PT" /></Wire>
                <Wire UId="48"><NameCon UId="34" Name="Q" /><IdentCon UId="26" /></Wire>
                <Wire UId="49"><NameCon UId="34" Name="ET" /><OpenCon UId="50" /></Wire>"""
u, next_cu_id = compile_unit(next_cu_id, "Network 5: Pha dung de cat 6s o che do AUTO", p5, w5)
units.append(u)

# Network 6: Timer 3s cho Xilanh cat trong pha dung 6s
p6 = "\n".join([
    access_global(21, "AUTO_CUT_PHASE"),
    access_time(22, "T#3s"),
    access_global(23, "DONE_AUTO_CUT_3S"),
    """                <Part Name="Contact" UId="24" />
                <Part Name="TON" Version="1.0" UId="25">
                  <Instance Scope="LocalVariable" UId="26">
                    <Component Name="TON_AUTO_CUT_3S" />
                  </Instance>
                  <TemplateValue Name="time_type" Type="Type">Time</TemplateValue>
                </Part>"""
])
w6 = """                <Wire UId="27"><Powerrail /><NameCon UId="24" Name="in" /></Wire>
                <Wire UId="28"><IdentCon UId="21" /><NameCon UId="24" Name="operand" /></Wire>
                <Wire UId="29"><NameCon UId="24" Name="out" /><NameCon UId="25" Name="IN" /></Wire>
                <Wire UId="30"><IdentCon UId="22" /><NameCon UId="25" Name="PT" /></Wire>
                <Wire UId="31"><NameCon UId="25" Name="Q" /><IdentCon UId="23" /></Wire>
                <Wire UId="32"><NameCon UId="25" Name="ET" /><OpenCon UId="33" /></Wire>"""
u, next_cu_id = compile_unit(next_cu_id, "Network 6: Dinh thoi gian Xilanh cat 3s trong pha dung AUTO", p6, w6)
units.append(u)

# Network 7a: Dieu khien dong co buoc (STEPPER_RUN)
p7 = "\n".join([
    access_global(21, "SWITCH"),
    access_global(22, "MODE_AUTO"),
    access_global(23, "AUTO_CUT_PHASE"),
    access_global(24, "MODE_AUTO"),
    access_global(25, "BTN_MANUAL"),
    access_global(26, "MANUAL_CUT_ACTIVE"),
    access_global(27, "STEPPER_RUN"),
    """                <Part Name="Contact" UId="29" />
                <Part Name="Contact" UId="30" />
                <Part Name="Contact" UId="31"><Negated Name="operand" /></Part>
                <Part Name="Contact" UId="32"><Negated Name="operand" /></Part>
                <Part Name="Contact" UId="33" />
                <Part Name="Contact" UId="34"><Negated Name="operand" /></Part>
                <Part Name="O" UId="35">
                  <TemplateValue Name="Card" Type="Cardinality">2</TemplateValue>
                </Part>
                <Part Name="Coil" UId="36" />"""
])
w7 = """                <Wire UId="38"><Powerrail /><NameCon UId="29" Name="in" /></Wire>
                <Wire UId="39"><IdentCon UId="21" /><NameCon UId="29" Name="operand" /></Wire>
                <Wire UId="40"><NameCon UId="29" Name="out" /><NameCon UId="30" Name="in" /><NameCon UId="32" Name="in" /></Wire>
                <Wire UId="41"><IdentCon UId="22" /><NameCon UId="30" Name="operand" /></Wire>
                <Wire UId="42"><NameCon UId="30" Name="out" /><NameCon UId="31" Name="in" /></Wire>
                <Wire UId="43"><IdentCon UId="23" /><NameCon UId="31" Name="operand" /></Wire>
                <Wire UId="44"><NameCon UId="31" Name="out" /><NameCon UId="35" Name="in1" /></Wire>
                <Wire UId="45"><IdentCon UId="24" /><NameCon UId="32" Name="operand" /></Wire>
                <Wire UId="46"><NameCon UId="32" Name="out" /><NameCon UId="33" Name="in" /></Wire>
                <Wire UId="47"><IdentCon UId="25" /><NameCon UId="33" Name="operand" /></Wire>
                <Wire UId="48"><NameCon UId="33" Name="out" /><NameCon UId="34" Name="in" /></Wire>
                <Wire UId="49"><IdentCon UId="26" /><NameCon UId="34" Name="operand" /></Wire>
                <Wire UId="50"><NameCon UId="34" Name="out" /><NameCon UId="35" Name="in2" /></Wire>
                <Wire UId="51"><NameCon UId="35" Name="out" /><NameCon UId="36" Name="in" /></Wire>
                <Wire UId="52"><IdentCon UId="27" /><NameCon UId="36" Name="operand" /></Wire>"""
u, next_cu_id = compile_unit(next_cu_id, "Network 7a: Dieu khien chay dong co buoc (STEPPER_RUN)", p7, w7)
units.append(u)

# Network 7b: Chon toc do AUTO (1600 Hz = 120 v/phut)
p7b = "\n".join([
    access_global(21, "SWITCH"),
    access_global(22, "MODE_AUTO"),
    access_global(23, "AUTO_CUT_PHASE"),
    access_global(24, "SPEED_AUTO"),
    """                <Part Name="Contact" UId="25" />
                <Part Name="Contact" UId="26" />
                <Part Name="Contact" UId="27"><Negated Name="operand" /></Part>
                <Part Name="Coil" UId="28" />"""
])
w7b = """                <Wire UId="29"><Powerrail /><NameCon UId="25" Name="in" /></Wire>
                <Wire UId="30"><IdentCon UId="21" /><NameCon UId="25" Name="operand" /></Wire>
                <Wire UId="31"><NameCon UId="25" Name="out" /><NameCon UId="26" Name="in" /></Wire>
                <Wire UId="32"><IdentCon UId="22" /><NameCon UId="26" Name="operand" /></Wire>
                <Wire UId="33"><NameCon UId="26" Name="out" /><NameCon UId="27" Name="in" /></Wire>
                <Wire UId="34"><IdentCon UId="23" /><NameCon UId="27" Name="operand" /></Wire>
                <Wire UId="35"><NameCon UId="27" Name="out" /><NameCon UId="28" Name="in" /></Wire>
                <Wire UId="36"><IdentCon UId="24" /><NameCon UId="28" Name="operand" /></Wire>"""
u, next_cu_id = compile_unit(next_cu_id, "Network 7b: Chon toc do AUTO (120 v/phut = 1600 Hz)", p7b, w7b)
units.append(u)

# Network 8: Dieu khien Xilanh cat (XILANH_CAT)
p8 = "\n".join([
    access_global(21, "SWITCH"),
    access_global(22, "MANUAL_CUT_ACTIVE"),
    access_global(23, "AUTO_CUT_PHASE"),
    access_global(24, "DONE_AUTO_CUT_3S"),
    access_global(25, "XILANH_CAT"),
    """                <Part Name="Contact" UId="26" />
                <Part Name="Contact" UId="27" />
                <Part Name="Contact" UId="28" />
                <Part Name="Contact" UId="29"><Negated Name="operand" /></Part>
                <Part Name="O" UId="30">
                  <TemplateValue Name="Card" Type="Cardinality">2</TemplateValue>
                </Part>
                <Part Name="Coil" UId="31" />"""
])
w8 = """                <Wire UId="32"><Powerrail /><NameCon UId="26" Name="in" /></Wire>
                <Wire UId="33"><IdentCon UId="21" /><NameCon UId="26" Name="operand" /></Wire>
                <Wire UId="34"><NameCon UId="26" Name="out" /><NameCon UId="27" Name="in" /><NameCon UId="28" Name="in" /></Wire>
                <Wire UId="35"><IdentCon UId="22" /><NameCon UId="27" Name="operand" /></Wire>
                <Wire UId="36"><NameCon UId="27" Name="out" /><NameCon UId="30" Name="in1" /></Wire>
                <Wire UId="37"><IdentCon UId="23" /><NameCon UId="28" Name="operand" /></Wire>
                <Wire UId="38"><NameCon UId="28" Name="out" /><NameCon UId="29" Name="in" /></Wire>
                <Wire UId="39"><IdentCon UId="24" /><NameCon UId="29" Name="operand" /></Wire>
                <Wire UId="40"><NameCon UId="29" Name="out" /><NameCon UId="30" Name="in2" /></Wire>
                <Wire UId="41"><NameCon UId="30" Name="out" /><NameCon UId="31" Name="in" /></Wire>
                <Wire UId="42"><IdentCon UId="25" /><NameCon UId="31" Name="operand" /></Wire>"""
u, next_cu_id = compile_unit(next_cu_id, "Network 8: Dieu khien Xilanh cat (3s tien cat, sau do loi xo hoi ve)", p8, w8)
units.append(u)

fb_xml = f"""{DOC_HEADER}
  <SW.Blocks.FB ID="0">
    <AttributeList>
      <Interface><Sections xmlns="http://www.siemens.com/automation/Openness/SW/Interface/v5">
  <Section Name="Input" />
  <Section Name="Output" />
  <Section Name="InOut" />
  <Section Name="Static">
    <Member Name="TON_MAN_CUT_3S" Datatype="TON_TIME" Version="1.0" />
    <Member Name="TON_AUTO_2M" Datatype="TON_TIME" Version="1.0" />
    <Member Name="TON_AUTO_6S" Datatype="TON_TIME" Version="1.0" />
    <Member Name="TON_AUTO_CUT_3S" Datatype="TON_TIME" Version="1.0" />
  </Section>
  <Section Name="Temp" />
  <Section Name="Constant" />
</Sections></Interface>
      <Name>FB_DuoiCatThep</Name>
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
              <Text>Project 8: Duoi, cat thep tu dong</Text>
            </AttributeList>
          </MultilingualTextItem>
        </ObjectList>
      </MultilingualText>
    </ObjectList>
  </SW.Blocks.FB>
</Document>
"""
with open(os.path.join(OUT_DIR, "FB_DuoiCatThep.xml"), "w", encoding="utf-8") as f:
    f.write(fb_xml)

fb_db_xml = f"""{DOC_HEADER}
  <SW.Blocks.InstanceDB ID="0">
    <AttributeList>
      <InstanceOfName>FB_DuoiCatThep</InstanceOfName>
      <InstanceOfType>FB</InstanceOfType>
      <Name>FB_DuoiCatThep_DB</Name>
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
with open(os.path.join(OUT_DIR, "FB_DuoiCatThep_DB.xml"), "w", encoding="utf-8") as f:
    f.write(fb_db_xml)

main_p = """                <Call UId="21">
                  <CallInfo Name="FB_DuoiCatThep" BlockType="FB">
                    <Instance Scope="GlobalVariable" UId="22">
                      <Component Name="FB_DuoiCatThep_DB" />
                    </Instance>
                  </CallInfo>
                </Call>"""
main_w = """                <Wire UId="23"><Powerrail /><NameCon UId="21" Name="en" /></Wire>"""
main_cu, _ = compile_unit(10, "Goi chuong trinh Duoi, cat thep tu dong", main_p, main_w)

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

print("Generated FB_DuoiCatThep.xml, FB_DuoiCatThep_DB.xml, and Main.xml")
