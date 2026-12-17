#pragma once
#include <stdint.h>
#include <stddef.h>
#define HIGH 1
#define LOW 0
#define OUTPUT 1
#define INPUT_PULLUP 2
#define constrain(x, a, b) ((x) < (a) ? (a) : ((x) > (b) ? (b) : (x)))
#define max(a, b) ((a) > (b) ? (a) : (b))
#define min(a, b) ((a) < (b) ? (a) : (b))
extern "C" int abs(int v) { return v < 0 ? -v : v; }
extern "C" unsigned long strtoul(const char *s, char **, int) {
  unsigned long value = 0;
  while (*s >= '0' && *s <= '9') value = value * 10 + *s++ - '0';
  return value;
}
static bool same(const char *a, const char *b) {
  while (*a && *a == *b) { ++a; ++b; }
  return *a == *b;
}
class String {
  char buf[140];
 public:
  bool operator==(const String &s) const {return same(buf,s.buf);}
  int lastIndexOf(char c) const {for(int i=length()-1;i>=0;--i) if(buf[i]==c)return i;return -1;}
  char charAt(unsigned i)const{return buf[i];}
  void toUpperCase(){for(int i=0;buf[i];i++)if(buf[i]>='a'&&buf[i]<='z')buf[i]-=32;}
  String() : String("") {}
  String(const char *s) { unsigned i = 0; while (s[i] && i < 139) { buf[i]=s[i]; ++i; } buf[i]=0; }
  String(unsigned long n) {
    char rev[20];
    unsigned i=0, j=0;
    do { rev[i++]='0'+n%10; n/=10; } while(n);
    while(i) buf[j++]=rev[--i];
    buf[j]=0;
  }
  unsigned length() const { unsigned n=0; while(buf[n]) ++n; return n; }
  void trim() {
    unsigned a=0, b=length(), j=0;
    while (a<b && buf[a]<=' ') ++a;
    while (b>a && buf[b-1]<=' ') --b;
    while (a<b) buf[j++]=buf[a++];
    buf[j]=0;
  }
  int indexOf(char c, unsigned start=0) const {
    for (unsigned i=start; i<length(); ++i) if(buf[i]==c) return i;
    return -1;
  }
  bool startsWith(const char *s) const {
    unsigned i=0; while(s[i] && s[i]==buf[i]) ++i; return !s[i];
  }
  String substring(unsigned start, unsigned end=65535) const {
    char out[140]; unsigned j=0, n=length();
    while (start<end && start<n) out[j++]=buf[start++];
    out[j]=0;
    return String(out);
  }
  long toInt() const { return buf[0]=='-' ? -(long)strtoul(buf+1, nullptr, 10) : strtoul(buf, nullptr, 10); }
  const char *c_str() const { return buf; }
  bool operator==(const char *s) const { return same(buf,s); }
  bool operator!=(const char *s) const { return !same(buf,s); }
  bool operator!=(const String &s) const { return !same(buf,s.buf); }
};
struct MockSerial {
  char log[32768];
  unsigned size;
  void begin(unsigned long) {}
  int available() { return 0; }
  int read() { return -1; }
  void print(char c) { if(size+1 < sizeof(log)) { log[size++]=c; log[size]=0; } }
  void print(const char *s) { while(*s) print(*s++); }
  void print(const String &s) { print(s.c_str()); }
  void print(unsigned long n) { print(String(n)); }
  void print(int n) { print((unsigned long)n); }
  template <typename T> void println(const T &v) { print(v); print('\n'); }
  void println() { print('\n'); }
  explicit operator bool() const { return true; }
} Serial;
static unsigned long fakeMs = 10;
static int pins[64];
unsigned long millis() { return fakeMs; }
void delay(unsigned long ms) { fakeMs += ms; }
void pinMode(int, int) {}
int digitalRead(int pin) { return pins[pin]; }
void digitalWrite(int, int) {}
void analogWrite(int, int) {}
void tone(int, unsigned) {}
void noTone(int) {}
bool ledcAttach(int, int, int) { return true; }
bool ledcDetach(int) { return true; }
bool ledcWrite(int, unsigned) { return true; }

int snprintf(char *b,unsigned,const char*,int x){const char *hex="0123456789ABCDEF";b[0]=hex[x>>4];b[1]=hex[x&15];b[2]=0;return 2;}
