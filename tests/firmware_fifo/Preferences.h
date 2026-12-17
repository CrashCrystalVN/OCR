#pragma once
struct Preferences {
  bool begin(const char *, bool) { return true; }
  void end() {}
  int getInt(const char *, int d) { return d; }
  bool getBool(const char *, bool d) { return d; }
  unsigned long getULong(const char *, unsigned long d) { return d; }
  void putInt(const char *, int) {}
  void putBool(const char *, bool) {}
  void putULong(const char *, unsigned long) {}
};
