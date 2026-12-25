#include "log.h"

#define LOG(text) write_line(text) /* "in a macro" */

struct output {
  void (*run)(const char *text); /* "the member itself" */
};

int main(void) {
  struct output out = {write_line}; /* "handed on" */
  write_line("call");
  LOG("macro");
  out.run("member that holds a function");
  return 0;
}
