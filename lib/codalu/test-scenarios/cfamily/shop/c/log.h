#ifndef LOG_H
#define LOG_H
/* Write a line to the log. */
void write_line(const char *text);
/* A place in the log. */
typedef struct {
  int line;
} position;
#endif
