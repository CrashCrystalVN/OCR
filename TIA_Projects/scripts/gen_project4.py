import os
from xml.sax.saxutils import escape

OUT_DIR = r"C:\Users\huy83\Downloads\OCR\TIA_Projects\scripts\xml_blocks_p4"
os.makedirs(OUT_DIR, exist_ok=True)

DOC_HEADER = """<?xml version="1.0" encoding="utf-8"?>
<Document>
  <Engineering version="V17" />
  <DocumentInfo>
    <Created>2026-12-10T21:35:00Z</Created>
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

# Network 1: Che do CT1 (tu giu)
p1 = "\n".join([
    access_global(21, "CT1"),
    access_global(22, "MODE_CT1"),
    access_global(23, "MODE_CT1"),
    access_global(24, "CT2"),
    access_global(25, "NUT_OFF"),
    """                <Part Name="Contact" UId="26" />
                <Part Name="Contact" UId="27" />
                <Part Name="O" UId="28">
                  <TemplateValue Name="Card" Type="Cardinality">2</TemplateValue>
                </Part>
                <Part Name="Contact" UId="29"><Negated Name="operand" /></Part>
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
u, next_cu_id = compile_unit(next_cu_id, "Network 1: Chon che do CT1 (Luan phien 5s)", p1, w1)
units.append(u)

# Network 2: Che do CT2 (tu giu)
p2 = "\n".join([
    access_global(21, "CT2"),
    access_global(22, "MODE_CT2"),
    access_global(23, "MODE_CT2"),
    access_global(24, "CT1"),
    access_global(25, "NUT_OFF"),
    """                <Part Name="Contact" UId="26" />
                <Part Name="Contact" UId="27" />
                <Part Name="O" UId="28">
                  <TemplateValue Name="Card" Type="Cardinality">2</TemplateValue>
                </Part>
                <Part Name="Contact" UId="29"><Negated Name="operand" /></Part>
                <Part Name="Contact" UId="30"><Negated Name="operand" /></Part>
                <Part Name="Coil" UId="31" />"""
])
w2 = """                <Wire UId="32"><Powerrail /><NameCon UId="26" Name="in" /><NameCon UId="27" Name="in" /></Wire>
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
u, next_cu_id = compile_unit(next_cu_id, "Network 2: Chon che do CT2 (Ca 2 den deu sang)", p2, w2)
units.append(u)

# Network 3: Timer 5s cho Den 1 va 5s cho Den 2
p3 = "\n".join([
    access_global(21, "MODE_CT1"),
    access_global(22, "DONE_5S_2"),
    access_time(23, "T#5s"),
    access_global(24, "DONE_5S_1"),
    access_global(25, "DONE_5S_1"),
    access_time(26, "T#5s"),
    access_global(27, "DONE_5S_2"),
    """                <Part Name="Contact" UId="28" />
                <Part Name="Contact" UId="29"><Negated Name="operand" /></Part>
                <Part Name="TON" Version="1.0" UId="30">
                  <Instance Scope="LocalVariable" UId="31">
                    <Component Name="TON_5S_1" />
                  </Instance>
                  <TemplateValue Name="time_type" Type="Type">Time</TemplateValue>
                </Part>
                <Part Name="Contact" UId="32" />
                <Part Name="TON" Version="1.0" UId="33">
                  <Instance Scope="LocalVariable" UId="34">
                    <Component Name="TON_5S_2" />
                  </Instance>
                  <TemplateValue Name="time_type" Type="Type">Time</TemplateValue>
                </Part>"""
])
w3 = """                <Wire UId="35"><Powerrail /><NameCon UId="28" Name="in" /><NameCon UId="32" Name="in" /></Wire>
                <Wire UId="36"><IdentCon UId="21" /><NameCon UId="28" Name="operand" /></Wire>
                <Wire UId="37"><NameCon UId="28" Name="out" /><NameCon UId="29" Name="in" /></Wire>
                <Wire UId="38"><IdentCon UId="22" /><NameCon UId="29" Name="operand" /></Wire>
                <Wire UId="39"><NameCon UId="29" Name="out" /><NameCon UId="30" Name="IN" /></Wire>
                <Wire UId="40"><IdentCon UId="23" /><NameCon UId="30" Name="PT" /></Wire>
                <Wire UId="41"><NameCon UId="30" Name="Q" /><IdentCon UId="24" /></Wire>
                <Wire UId="42"><NameCon UId="30" Name="ET" /><OpenCon UId="47" /></Wire>
                <Wire UId="43"><IdentCon UId="25" /><NameCon UId="32" Name="operand" /></Wire>
                <Wire UId="44"><NameCon UId="32" Name="out" /><NameCon UId="33" Name="IN" /></Wire>
                <Wire UId="45"><IdentCon UId="26" /><NameCon UId="33" Name="PT" /></Wire>
                <Wire UId="46"><NameCon UId="33" Name="Q" /><IdentCon UId="27" /></Wire>
                <Wire UId="48"><NameCon UId="33" Name="ET" /><OpenCon UId="49" /></Wire>"""
u, next_cu_id = compile_unit(next_cu_id, "Network 3: Dinh thoi 5s Den 1 va 5s Den 2", p3, w3)
units.append(u)

# Network 4: Dieu khien DEN_1
p4 = "\n".join([
    access_global(21, "MODE_CT2"),
    access_global(22, "MODE_CT1"),
    access_global(23, "DONE_5S_1"),
    access_global(24, "DEN_1"),
    """                <Part Name="Contact" UId="25" />
                <Part Name="Contact" UId="26" />
                <Part Name="Contact" UId="27"><Negated Name="operand" /></Part>
                <Part Name="O" UId="28">
                  <TemplateValue Name="Card" Type="Cardinality">2</TemplateValue>
                </Part>
                <Part Name="Coil" UId="29" />"""
])
w4 = """                <Wire UId="30"><Powerrail /><NameCon UId="25" Name="in" /><NameCon UId="26" Name="in" /></Wire>
                <Wire UId="31"><IdentCon UId="21" /><NameCon UId="25" Name="operand" /></Wire>
                <Wire UId="32"><NameCon UId="25" Name="out" /><NameCon UId="28" Name="in1" /></Wire>
                <Wire UId="33"><IdentCon UId="22" /><NameCon UId="26" Name="operand" /></Wire>
                <Wire UId="34"><NameCon UId="26" Name="out" /><NameCon UId="27" Name="in" /></Wire>
                <Wire UId="35"><IdentCon UId="23" /><NameCon UId="27" Name="operand" /></Wire>
                <Wire UId="36"><NameCon UId="27" Name="out" /><NameCon UId="28" Name="in2" /></Wire>
                <Wire UId="37"><NameCon UId="28" Name="out" /><NameCon UId="29" Name="in" /></Wire>
                <Wire UId="38"><IdentCon UId="24" /><NameCon UId="29" Name="operand" /></Wire>"""
u, next_cu_id = compile_unit(next_cu_id, "Network 4: Dieu khien DEN_1", p4, w4)
units.append(u)

# Network 5: Dieu khien DEN_2
p5 = "\n".join([
    access_global(21, "MODE_CT2"),
    access_global(22, "MODE_CT1"),
    access_global(23, "DONE_5S_1"),
    access_global(24, "DEN_2"),
    """                <Part Name="Contact" UId="25" />
                <Part Name="Contact" UId="26" />
                <Part Name="Contact" UId="27" />
                <Part Name="O" UId="28">
                  <TemplateValue Name="Card" Type="Cardinality">2</TemplateValue>
                </Part>
                <Part Name="Coil" UId="29" />"""
])
w5 = """                <Wire UId="30"><Powerrail /><NameCon UId="25" Name="in" /><NameCon UId="26" Name="in" /></Wire>
                <Wire UId="31"><IdentCon UId="21" /><NameCon UId="25" Name="operand" /></Wire>
                <Wire UId="32"><NameCon UId="25" Name="out" /><NameCon UId="28" Name="in1" /></Wire>
                <Wire UId="33"><IdentCon UId="22" /><NameCon UId="26" Name="operand" /></Wire>
                <Wire UId="34"><NameCon UId="26" Name="out" /><NameCon UId="27" Name="in" /></Wire>
                <Wire UId="35"><IdentCon UId="23" /><NameCon UId="27" Name="operand" /></Wire>
                <Wire UId="36"><NameCon UId="27" Name="out" /><NameCon UId="28" Name="in2" /></Wire>
                <Wire UId="37"><NameCon UId="28" Name="out" /><NameCon UId="29" Name="in" /></Wire>
                <Wire UId="38"><IdentCon UId="24" /><NameCon UId="29" Name="operand" /></Wire>"""
u, next_cu_id = compile_unit(next_cu_id, "Network 5: Dieu khien DEN_2", p5, w5)
units.append(u)

fb_xml = f"""{DOC_HEADER}
  <SW.Blocks.FB ID="0">
    <AttributeList>
      <Interface><Sections xmlns="http://www.siemens.com/automation/Openness/SW/Interface/v5">
  <Section Name="Input" />
  <Section Name="Output" />
  <Section Name="InOut" />
  <Section Name="Static">
    <Member Name="TON_5S_1" Datatype="TON_TIME" Version="1.0" />
    <Member Name="TON_5S_2" Datatype="TON_TIME" Version="1.0" />
  </Section>
  <Section Name="Temp" />
  <Section Name="Constant" />
</Sections></Interface>
      <Name>FB_DieuKhienDen</Name>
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
              <Text>Project 4: Dieu khien den</Text>
            </AttributeList>
          </MultilingualTextItem>
        </ObjectList>
      </MultilingualText>
    </ObjectList>
  </SW.Blocks.FB>
</Document>
"""
with open(os.path.join(OUT_DIR, "FB_DieuKhienDen.xml"), "w", encoding="utf-8") as f:
    f.write(fb_xml)

fb_db_xml = f"""{DOC_HEADER}
  <SW.Blocks.InstanceDB ID="0">
    <AttributeList>
      <InstanceOfName>FB_DieuKhienDen</InstanceOfName>
      <InstanceOfType>FB</InstanceOfType>
      <Name>FB_DieuKhienDen_DB</Name>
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
with open(os.path.join(OUT_DIR, "FB_DieuKhienDen_DB.xml"), "w", encoding="utf-8") as f:
    f.write(fb_db_xml)

main_p = """                <Call UId="21">
                  <CallInfo Name="FB_DieuKhienDen" BlockType="FB">
                    <Instance Scope="GlobalVariable" UId="22">
                      <Component Name="FB_DieuKhienDen_DB" />
                    </Instance>
                  </CallInfo>
                </Call>"""
main_w = """                <Wire UId="23"><Powerrail /><NameCon UId="21" Name="en" /></Wire>"""
main_cu, _ = compile_unit(10, "Goi chuong trinh Dieu khien den", main_p, main_w)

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

print("Generated FB_DieuKhienDen.xml, FB_DieuKhienDen_DB.xml, and Main.xml")
