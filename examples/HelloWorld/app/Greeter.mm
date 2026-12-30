#import "Greeter.h"

#include <stdexcept>
#include <string>

static std::string greeting(const std::string &name) {
    if (name.empty()) {
        throw std::invalid_argument("no name");
    }
    return "Hello, " + name + "!";
}

@implementation Greeter

+ (NSString *)greetingFor:(NSString *)name {
    try {
        return @(greeting(name.UTF8String).c_str());
    } catch (const std::exception &error) {
        return @(error.what());
    }
}

@end
