import os
from xml.sax.saxutils import escape

OUT_DIR = r"C:\Users\huy83\Downloads\OCR\TIA_Projects\scripts\xml_blocks_p5"
os.makedirs(OUT_DIR, exist_ok=True)

DOC_HEADER = """<?xml version="1.0" encoding="utf-8"?>
<Document>
  <Engineering version="V17" />
  <DocumentInfo>
    <Created>2026-12-10T21:28:00Z</Created>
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

def make_step_move(uid_start: int, title: str, cond_var: str, eq_val: int, next_val: int, neg_cond: bool = False):
    p = "\n".join([
        access_global(21, "STEP"),
        access_literal(22, "Int", str(eq_val)),
        access_global(23, cond_var),
        access_literal(24, "Int", str(next_val)),
        access_global(25, "STEP"),
        f"""                <Part Name="Eq" UId="26">
                  <TemplateValue Name="SrcType" Type="Type">Int</TemplateValue>
                </Part>
                <Part Name="Contact" UId="27">{'<Negated Name="operand" />' if neg_cond else ''}</Part>
                <Part Name="Move" UId="28" DisabledENO="true">
                  <TemplateValue Name="Card" Type="Cardinality">1</TemplateValue>
                </Part>"""
    ])
    w = """                <Wire UId="29"><Powerrail /><NameCon UId="26" Name="pre" /></Wire>
                <Wire UId="30"><IdentCon UId="21" /><NameCon UId="26" Name="in1" /></Wire>
                <Wire UId="31"><IdentCon UId="22" /><NameCon UId="26" Name="in2" /></Wire>
                <Wire UId="32"><NameCon UId="26" Name="out" /><NameCon UId="27" Name="in" /></Wire>
                <Wire UId="33"><IdentCon UId="23" /><NameCon UId="27" Name="operand" /></Wire>
                <Wire UId="34"><NameCon UId="27" Name="out" /><NameCon UId="28" Name="en" /></Wire>
                <Wire UId="35"><IdentCon UId="24" /><NameCon UId="28" Name="in" /></Wire>
                <Wire UId="36"><NameCon UId="28" Name="out1" /><IdentCon UId="25" /></Wire>"""
    return compile_unit(uid_start, title, p, w)

units = []
next_cu_id = 10

# Network 1: Bam START -> SYS_RUN=1, STOP_REQ=0, STEP=1 (lui ve CTHT1)
p1 = "\n".join([
    access_global(21, "START"),
    access_global(22, "SYS_RUN"),
    access_global(23, "STOP_REQ"),
    access_literal(24, "Int", "1"),
    access_global(25, "STEP"),
    """                <Part Name="Contact" UId="26" />
                <Part Name="SCoil" UId="27" />
                <Part Name="RCoil" UId="28" />
                <Part Name="Move" UId="29" DisabledENO="true">
                  <TemplateValue Name="Card" Type="Cardinality">1</TemplateValue>
                </Part>"""
])
w1 = """                <Wire UId="30"><Powerrail /><NameCon UId="26" Name="in" /></Wire>
                <Wire UId="31"><IdentCon UId="21" /><NameCon UId="26" Name="operand" /></Wire>
                <Wire UId="32"><NameCon UId="26" Name="out" /><NameCon UId="27" Name="in" /><NameCon UId="28" Name="in" /><NameCon UId="29" Name="en" /></Wire>
                <Wire UId="33"><IdentCon UId="22" /><NameCon UId="27" Name="operand" /></Wire>
                <Wire UId="34"><IdentCon UId="23" /><NameCon UId="28" Name="operand" /></Wire>
                <Wire UId="35"><IdentCon UId="24" /><NameCon UId="29" Name="in" /></Wire>
                <Wire UId="36"><NameCon UId="29" Name="out1" /><IdentCon UId="25" /></Wire>"""
u, next_cu_id = compile_unit(next_cu_id, "Network 1: Bam START -> Chay he thong, lui ve CTHT1 (STEP=1)", p1, w1)
units.append(u)

# Network 2: Bam STOP -> SYS_RUN=0, STOP_REQ=1, STEP=1 (lui ve CTHT1 roi dung)
p2 = "\n".join([
    access_global(21, "STOP"),
    access_global(22, "SYS_RUN"),
    access_global(23, "STOP_REQ"),
    access_literal(24, "Int", "1"),
    access_global(25, "STEP"),
    """                <Part Name="Contact" UId="26" />
                <Part Name="RCoil" UId="27" />
                <Part Name="SCoil" UId="28" />
                <Part Name="Move" UId="29" DisabledENO="true">
                  <TemplateValue Name="Card" Type="Cardinality">1</TemplateValue>
                </Part>"""
])
w2 = """                <Wire UId="30"><Powerrail /><NameCon UId="26" Name="in" /></Wire>
                <Wire UId="31"><IdentCon UId="21" /><NameCon UId="26" Name="operand" /></Wire>
                <Wire UId="32"><NameCon UId="26" Name="out" /><NameCon UId="27" Name="in" /><NameCon UId="28" Name="in" /><NameCon UId="29" Name="en" /></Wire>
                <Wire UId="33"><IdentCon UId="22" /><NameCon UId="27" Name="operand" /></Wire>
                <Wire UId="34"><IdentCon UId="23" /><NameCon UId="28" Name="operand" /></Wire>
                <Wire UId="35"><IdentCon UId="24" /><NameCon UId="29" Name="in" /></Wire>
                <Wire UId="36"><NameCon UId="29" Name="out1" /><IdentCon UId="25" /></Wire>"""
u, next_cu_id = compile_unit(next_cu_id, "Network 2: Bam STOP -> Yeu cau dung, lui ve CTHT1 (STEP=1)", p2, w2)
units.append(u)

# Network 3: STEP=1 & CTHT1 & STOP_REQ -> STEP=0, STOP_REQ=0
p3 = "\n".join([
    access_global(21, "STEP"),
    access_literal(22, "Int", "1"),
    access_global(23, "CTHT1"),
    access_global(24, "STOP_REQ"),
    access_global(25, "STOP_REQ"),
    access_literal(26, "Int", "0"),
    access_global(27, "STEP"),
    """                <Part Name="Eq" UId="28">
                  <TemplateValue Name="SrcType" Type="Type">Int</TemplateValue>
                </Part>
                <Part Name="Contact" UId="29" />
                <Part Name="Contact" UId="30" />
                <Part Name="RCoil" UId="31" />
                <Part Name="Move" UId="32" DisabledENO="true">
                  <TemplateValue Name="Card" Type="Cardinality">1</TemplateValue>
                </Part>"""
])
w3 = """                <Wire UId="33"><Powerrail /><NameCon UId="28" Name="pre" /></Wire>
                <Wire UId="34"><IdentCon UId="21" /><NameCon UId="28" Name="in1" /></Wire>
                <Wire UId="35"><IdentCon UId="22" /><NameCon UId="28" Name="in2" /></Wire>
                <Wire UId="36"><NameCon UId="28" Name="out" /><NameCon UId="29" Name="in" /></Wire>
                <Wire UId="37"><IdentCon UId="23" /><NameCon UId="29" Name="operand" /></Wire>
                <Wire UId="38"><NameCon UId="29" Name="out" /><NameCon UId="30" Name="in" /></Wire>
                <Wire UId="39"><IdentCon UId="24" /><NameCon UId="30" Name="operand" /></Wire>
                <Wire UId="40"><NameCon UId="30" Name="out" /><NameCon UId="31" Name="in" /><NameCon UId="32" Name="en" /></Wire>
                <Wire UId="41"><IdentCon UId="25" /><NameCon UId="31" Name="operand" /></Wire>
                <Wire UId="42"><IdentCon UId="26" /><NameCon UId="32" Name="in" /></Wire>
                <Wire UId="43"><NameCon UId="32" Name="out1" /><IdentCon UId="27" /></Wire>"""
u, next_cu_id = compile_unit(next_cu_id, "Network 3: Cham CTHT1 khi dang STOP -> Dung han (STEP=0)", p3, w3)
units.append(u)

# Network 4..10: Cac buoc chuyen trang thai
u, next_cu_id = make_step_move(next_cu_id, "Network 4: Cham CTHT1 khi dang RUN -> Dung 3s (STEP=2)", "CTHT1", 1, 2)
units.append(u)
u, next_cu_id = make_step_move(next_cu_id, "Network 5: Het 3s tai CTHT1 -> Tien toi CTHT2 (STEP=3)", "DONE_3S", 2, 3)
units.append(u)
u, next_cu_id = make_step_move(next_cu_id, "Network 6: Cham CTHT2 -> Dung 3s (STEP=4)", "CTHT2", 3, 4)
units.append(u)
u, next_cu_id = make_step_move(next_cu_id, "Network 7: Het 3s tai CTHT2 -> Tien toi CTHT3 (STEP=5)", "DONE_3S", 4, 5)
units.append(u)
u, next_cu_id = make_step_move(next_cu_id, "Network 8: Cham CTHT3 -> Dung 3s (STEP=6)", "CTHT3", 5, 6)
units.append(u)
u, next_cu_id = make_step_move(next_cu_id, "Network 9: Het 3s tai CTHT3 -> Lui ve CTHT1 (STEP=7)", "DONE_3S", 6, 7)
units.append(u)
u, next_cu_id = make_step_move(next_cu_id, "Network 10: Cham CTHT1 cuoi chu trinh -> Dung 3s lap lai (STEP=2)", "CTHT1", 7, 2)
units.append(u)

# Network 11: Timer dung 3s tai cac CTHT (STEP == 2 OR STEP == 4 OR STEP == 6)
p11 = "\n".join([
    access_global(21, "STEP"),
    access_literal(22, "Int", "2"),
    access_global(23, "STEP"),
    access_literal(24, "Int", "4"),
    access_global(25, "STEP"),
    access_literal(26, "Int", "6"),
    access_time_val := access_literal(27, "Time", "T#3s"),
    access_global(28, "DONE_3S"),
    """                <Part Name="Eq" UId="29">
                  <TemplateValue Name="SrcType" Type="Type">Int</TemplateValue>
                </Part>
                <Part Name="Eq" UId="30">
                  <TemplateValue Name="SrcType" Type="Type">Int</TemplateValue>
                </Part>
                <Part Name="Eq" UId="31">
                  <TemplateValue Name="SrcType" Type="Type">Int</TemplateValue>
                </Part>
                <Part Name="O" UId="32">
                  <TemplateValue Name="Card" Type="Cardinality">3</TemplateValue>
                </Part>
                <Part Name="TON" Version="1.0" UId="33">
                  <Instance Scope="LocalVariable" UId="34">
                    <Component Name="TON_3S" />
                  </Instance>
                  <TemplateValue Name="time_type" Type="Type">Time</TemplateValue>
                </Part>"""
])
w11 = """                <Wire UId="35"><Powerrail /><NameCon UId="29" Name="pre" /><NameCon UId="30" Name="pre" /><NameCon UId="31" Name="pre" /></Wire>
                <Wire UId="36"><IdentCon UId="21" /><NameCon UId="29" Name="in1" /></Wire>
                <Wire UId="37"><IdentCon UId="22" /><NameCon UId="29" Name="in2" /></Wire>
                <Wire UId="38"><IdentCon UId="23" /><NameCon UId="30" Name="in1" /></Wire>
                <Wire UId="39"><IdentCon UId="24" /><NameCon UId="30" Name="in2" /></Wire>
                <Wire UId="40"><IdentCon UId="25" /><NameCon UId="31" Name="in1" /></Wire>
                <Wire UId="41"><IdentCon UId="26" /><NameCon UId="31" Name="in2" /></Wire>
                <Wire UId="42"><NameCon UId="29" Name="out" /><NameCon UId="32" Name="in1" /></Wire>
                <Wire UId="43"><NameCon UId="30" Name="out" /><NameCon UId="32" Name="in2" /></Wire>
                <Wire UId="44"><NameCon UId="31" Name="out" /><NameCon UId="32" Name="in3" /></Wire>
                <Wire UId="45"><NameCon UId="32" Name="out" /><NameCon UId="33" Name="IN" /></Wire>
                <Wire UId="46"><IdentCon UId="27" /><NameCon UId="33" Name="PT" /></Wire>
                <Wire UId="47"><NameCon UId="33" Name="Q" /><IdentCon UId="28" /></Wire>
                <Wire UId="48"><NameCon UId="33" Name="ET" /><OpenCon UId="49" /></Wire>"""
u, next_cu_id = compile_unit(next_cu_id, "Network 11: Timer dung 3s moi lan cham CTHT", p11, w11)
units.append(u)

# Network 12: Dieu khien XL_TIEN (STEP == 3 OR STEP == 5)
p12 = "\n".join([
    access_global(21, "STEP"),
    access_literal(22, "Int", "3"),
    access_global(23, "STEP"),
    access_literal(24, "Int", "5"),
    access_global(25, "XL_TIEN"),
    """                <Part Name="Eq" UId="26">
                  <TemplateValue Name="SrcType" Type="Type">Int</TemplateValue>
                </Part>
                <Part Name="Eq" UId="27">
                  <TemplateValue Name="SrcType" Type="Type">Int</TemplateValue>
                </Part>
                <Part Name="O" UId="28">
                  <TemplateValue Name="Card" Type="Cardinality">2</TemplateValue>
                </Part>
                <Part Name="Coil" UId="29" />"""
])
w12 = """                <Wire UId="30"><Powerrail /><NameCon UId="26" Name="pre" /><NameCon UId="27" Name="pre" /></Wire>
                <Wire UId="31"><IdentCon UId="21" /><NameCon UId="26" Name="in1" /></Wire>
                <Wire UId="32"><IdentCon UId="22" /><NameCon UId="26" Name="in2" /></Wire>
                <Wire UId="33"><IdentCon UId="23" /><NameCon UId="27" Name="in1" /></Wire>
                <Wire UId="34"><IdentCon UId="24" /><NameCon UId="27" Name="in2" /></Wire>
                <Wire UId="35"><NameCon UId="26" Name="out" /><NameCon UId="28" Name="in1" /></Wire>
                <Wire UId="36"><NameCon UId="27" Name="out" /><NameCon UId="28" Name="in2" /></Wire>
                <Wire UId="37"><NameCon UId="28" Name="out" /><NameCon UId="29" Name="in" /></Wire>
                <Wire UId="38"><IdentCon UId="25" /><NameCon UId="29" Name="operand" /></Wire>"""
u, next_cu_id = compile_unit(next_cu_id, "Network 12: Dieu khien Xilanh tien (XL_TIEN)", p12, w12)
units.append(u)

# Network 13: Dieu khien XL_LUI (STEP == 1 OR STEP == 7)
p13 = "\n".join([
    access_global(21, "STEP"),
    access_literal(22, "Int", "1"),
    access_global(23, "STEP"),
    access_literal(24, "Int", "7"),
    access_global(25, "XL_LUI"),
    """                <Part Name="Eq" UId="26">
                  <TemplateValue Name="SrcType" Type="Type">Int</TemplateValue>
                </Part>
                <Part Name="Eq" UId="27">
                  <TemplateValue Name="SrcType" Type="Type">Int</TemplateValue>
                </Part>
                <Part Name="O" UId="28">
                  <TemplateValue Name="Card" Type="Cardinality">2</TemplateValue>
                </Part>
                <Part Name="Coil" UId="29" />"""
])
w13 = """                <Wire UId="30"><Powerrail /><NameCon UId="26" Name="pre" /><NameCon UId="27" Name="pre" /></Wire>
                <Wire UId="31"><IdentCon UId="21" /><NameCon UId="26" Name="in1" /></Wire>
                <Wire UId="32"><IdentCon UId="22" /><NameCon UId="26" Name="in2" /></Wire>
                <Wire UId="33"><IdentCon UId="23" /><NameCon UId="27" Name="in1" /></Wire>
                <Wire UId="34"><IdentCon UId="24" /><NameCon UId="27" Name="in2" /></Wire>
                <Wire UId="35"><NameCon UId="26" Name="out" /><NameCon UId="28" Name="in1" /></Wire>
                <Wire UId="36"><NameCon UId="27" Name="out" /><NameCon UId="28" Name="in2" /></Wire>
                <Wire UId="37"><NameCon UId="28" Name="out" /><NameCon UId="29" Name="in" /></Wire>
                <Wire UId="38"><IdentCon UId="25" /><NameCon UId="29" Name="operand" /></Wire>"""
u, next_cu_id = compile_unit(next_cu_id, "Network 13: Dieu khien Xilanh lui (XL_LUI)", p13, w13)
units.append(u)

fb_xml = f"""{DOC_HEADER}
  <SW.Blocks.FB ID="0">
    <AttributeList>
      <Interface><Sections xmlns="http://www.siemens.com/automation/Openness/SW/Interface/v5">
  <Section Name="Input" />
  <Section Name="Output" />
  <Section Name="InOut" />
  <Section Name="Static">
    <Member Name="TON_3S" Datatype="TON_TIME" Version="1.0" />
  </Section>
  <Section Name="Temp" />
  <Section Name="Constant" />
</Sections></Interface>
      <Name>FB_DieuKhienXilanh</Name>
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
              <Text>Project 5: Dieu khien xilanh (Van 5/3 dong giua)</Text>
            </AttributeList>
          </MultilingualTextItem>
        </ObjectList>
      </MultilingualText>
    </ObjectList>
  </SW.Blocks.FB>
</Document>
"""
with open(os.path.join(OUT_DIR, "FB_DieuKhienXilanh.xml"), "w", encoding="utf-8") as f:
    f.write(fb_xml)

fb_db_xml = f"""{DOC_HEADER}
  <SW.Blocks.InstanceDB ID="0">
    <AttributeList>
      <InstanceOfName>FB_DieuKhienXilanh</InstanceOfName>
      <InstanceOfType>FB</InstanceOfType>
      <Name>FB_DieuKhienXilanh_DB</Name>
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
with open(os.path.join(OUT_DIR, "FB_DieuKhienXilanh_DB.xml"), "w", encoding="utf-8") as f:
    f.write(fb_db_xml)

main_p = """                <Call UId="21">
                  <CallInfo Name="FB_DieuKhienXilanh" BlockType="FB">
                    <Instance Scope="GlobalVariable" UId="22">
                      <Component Name="FB_DieuKhienXilanh_DB" />
                    </Instance>
                  </CallInfo>
                </Call>"""
main_w = """                <Wire UId="23"><Powerrail /><NameCon UId="21" Name="en" /></Wire>"""
main_cu, _ = compile_unit(10, "Goi chuong trinh Dieu khien xilanh", main_p, main_w)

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

print("Generated FB_DieuKhienXilanh.xml, FB_DieuKhienXilanh_DB.xml, and Main.xml")
