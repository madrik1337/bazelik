import Greeter
import Observation
import SwiftUI

@Observable
final class Model {
    var name = "Windows"
}

struct ContentView: View {
    @State private var model = Model()

    var body: some View {
        VStack(spacing: 16) {
            Image("Dot")
            Text(Greeter.greeting(for: model.name))
            TextField("Name", text: $model.name).textFieldStyle(.roundedBorder)
        }
        .padding()
    }
}

@main
struct HelloWorldApp: App {
    var body: some Scene {
        WindowGroup { ContentView() }
    }
}
