#include "report.h"
#include_next "part.c"
#include PART
#ifndef PART
#error error in the text of a directive
#endif
#define FAIL(text) error(text)
#define LOG(value) print("save %d", value) // save it
#define KEEP(value) save(value)

int make(void) { return new(1); }
int main(void) {
  error("main");
  FAIL("macro");
  LOG(1);
  return helper();
}
