#include <map>

#include "shop/store.h"

namespace {
// Not the helper of store.cpp.
int checked(int value, const char *note) { return value; }

class Loud : public shop::Store {
 public:
  using shop::Store::Store;
  int get(const std::string &key, const char *note) const override { return 0; }
};
}  // namespace

int lookups(const shop::Store &any, const shop::Cache &cache, const shop::List &list) {
  std::map<std::string, int> seen;
  // any.get("a comment") is no use.
  any.get("k", "through the base class");
  cache.get("k", "the override");
  list.get(1, "another class");
  shop::usual("function").get("k", "result of a function");
  seen.at("library member");
  return seen.size() + any.size("inline method") + TWICE(3);  // "macro"
}

template <typename T>
int generic(const T &store) {
  return store.get("k", "template parameter");
}

void functions(void (*run)(const char *)) {  // "the pointer itself"
  run("function pointer");
  shop::run("the function");
  shop::run(2, "overload with a number");
  checked(1, "helper of the other file");
}
