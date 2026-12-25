#pragma once
#include <map>
#include <string>

#define SHOP_API __attribute__((visibility("default")))
/// Twice `x`.
#define TWICE(x) ((x) + (x))

namespace shop {

/// Keeps values by key.
class SHOP_API Store {
 public:
  /// Open the store at a path.
  explicit Store(const std::string &path);
  virtual ~Store();
  /// Look a value up.
  virtual int get(const std::string &key, const char *note) const;
  /// How many values there are.
  int size(const char *note) const { return 1; }
};

/// A store that remembers what was looked up.
class SHOP_API Cache : public Store {
 public:
  using Store::Store;
  int get(const std::string &key, const char *note) const override;
};

/// A list. It is no store.
class List {
 public:
  /// Give the item at a position.
  int get(int at, const char *note) const;
};

/// Open the usual store.
Store &usual(const char *note);
/// Run the shop.
void run(int times, const char *note);
/// Run the shop once.
void run(const char *note);

}  // namespace shop
