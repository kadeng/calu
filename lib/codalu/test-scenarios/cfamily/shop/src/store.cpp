#include "shop/store.h"

namespace shop {

static int checked(int value, const char *note) { return value; }

Store::Store(const std::string &path) {}
Store::~Store() {}

int Store::get(const std::string &key, const char *note) const { return checked(1, "helper here"); }
int Cache::get(const std::string &key, const char *note) const { return Store::get(key, "base class"); }
int List::get(int at, const char *note) const { return at; }

Store &usual(const char *note) {
  static Store store("the constructor");
  return store;
}
void run(int times, const char *note) {}
void run(const char *note) {
  run(1, "overload with two");
}

}  // namespace shop
