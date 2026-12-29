# External-validity trial: local-raytracer-baseline

- Repo: java-raytracer @ 6361f7596e95 (97 commits, 41 Java files, 3056 LOC, tests: none)
- Judge: local-model; embedder: BAAI/bge-m3
- Total calls: {'explorer': 4, 'judge': 223, 'splitter': 47, 'triage': 39, 'miner': 50, 'embedding_texts': 297}
- Graph: {'entities': 34, 'observations': 191, 'work_items': 28, 'edges': 565, 'judge_cache': 177, 'work_by_status': {'blocked': 3, 'claimed': 1, 'done': 1, 'ready': 23}, 'observations_by_status': {'active': 118, 'duplicate': 24, 'split': 42, 'stale': 1, 'superseded': 6}, 'edges_by_type': {'about': 216, 'contradicts': 2, 'depends_on': 2, 'duplicates': 27, 'justifies': 128, 'related': 54, 'split_from': 136}}; live edge census {'about': 216, 'split_from': 136, 'duplicates': 27, 'related': 54, 'justifies': 128, 'contradicts': 2, 'depends_on': 2}
- Repeat-sweep stability: {'work_changed': False, 'edges_changed': False, 'observations_changed': False}
- Verdict replay: 40 replayed, 0 flips

## Explorer observations

### explorer-geometry
- [class:Vector3d] Vector3d is documented as Immutable and its x, y, z fields are final, but public static Vector3d ZERO is non-final and mutable via reassignment, contradicting immutability of the shared constant.
- [method:Vector3d.getCoordiateByName] Vector3d.getCoordiateByName calls FieldUtils.getField(Vector3d.class, coord) without forceAccess and dereferences the result in coordField.getDouble(this) inside try, so an unknown or non-public coordinate name yields a NullPointerException wrapped as RuntimeException rather than a clear validation error; the method name also misspells Coordinate as Coordiate.
- [method:Vector3d.toUnitVector] Vector3d.toUnitVector divides by getMagnitude() with no zero check, so calling it on the zero vector (e.g. Vector3d.ZERO) produces NaN components instead of an exception or defined fallback.
- [method:Sphere3d.isHitByRay] Sphere3d.isHitByRay names the discriminant term 'shitTerm' (a typo for shiftTerm) and computes time_1/time_2 from it, indicating a naming defect in production code.
- [method:ShapeFactory.correctNormal] ShapeFactory.correctNormal is private and has no call sites in ShapeFactory.java, while buildAxisAlignedTriangleBox and buildMengerSponge return triangles without invoking it, so the normal-correction logic is dead/unused within the assigned files.
- [class:MengerSponge] MengerSponge.normalAtSurfacePoint throws sun.reflect.generics.reflectiveObjects.NotImplementedException, an internal JDK sun.* API, instead of a public exception type, making the class dependent on an obsolete/internal API.
- [method:MengerSponge.mengerTriangleHit] MengerSponge.mengerTriangleHit initializes minHitT to Double.MIN_VALUE (the smallest positive double, not negative infinity) and only updates it when shapeHit.getT() < minHitT, so a valid hit with t greater than Double.MIN_VALUE is still accepted only via the minHit==null guard, making the initial value misleading and fragile.
- [class:RayCastArguments] RayCastArguments declares public mutable fields beta, gamma, and t with no constructor, getters, or setters, and no usage appears in the assigned geometry files, suggesting duplicated/unused ray-intersection state versus Triangle3d.isHitByRay local variables.

### explorer-engine
- [method:RayTracer.getRefractionVector] RayTracer.getRefractionVector calls clamp(-1, 1, I.dot(N)) but clamp signature is clamp(val, min, max), so arguments are reversed and cosi is always Math.max(1, Math.min(I.dot(N), -1)) = 1, corrupting refraction.
- [method:RayTracer.fresnel] RayTracer.fresnel repeats the same reversed clamp(-1, 1, I.dot(N)) call, so its cosi is always 1 and sint/cost calculations are incorrect for non-normal incidence.
- [method:RayTracer.isInShadow] RayTracer.isInShadow computes tThatHitsLight only from the x-component, (lightLocation.x - hitLoc.x) / directionToLight.x, which divides by zero when directionToLight.x is 0 and ignores y/z, so shadow maxT can be infinite, negative, or wrong.
- [method:Camera.iterateOverScreenRegion] Camera.iterateOverScreenRegion comment says 'mirror on y axis' but code mirrors x via si = (screenResolution.width - 1) - i while using j unchanged, so the horizontal/vertical mirroring contradicts the comment.
- [method:KDTree.getLeafNodes] KDTree.getLeafNodes is private and never called anywhere in KDTree; leaf collection is done via visitLeafNodes in init, making getLeafNodes dead code in the assigned files.
- [method:KDTree.splitShapesByAxisAvgLongestAxis] KDTree.splitShapesByAxisAvgLongestAxis and its helper splitShapesByAxisPoint are never called; KDTree.populateTreeHelper uses only getBestSplitSahStrategy, leaving the average-longest-axis split strategy unused.
- [method:KDTree.init] KDTree.init increments the shared non-volatile int builtShapesCount from populateTreeHelper, including from parallel Globals.executorService leaf tasks, creating a data race on the progress counter reported by the Timer.
- [class:Surface] Surface.isRefractive() is defined solely as iof != null, and RayTracer uses getIof() for index-of-refraction values, so refractivity is implicitly encoded by nullability of the misspelled Iof field rather than an explicit flag.

### explorer-app
- [method:MainEntry.main] MainEntry.main parses teapot.obj via ObjFileParser.parseObjFile into 'teapot' but the only use, '//shapes.addAll(teapot);', is commented out, so the parsed teapot is never added to SceneModel.
- [method:MainEntry.main] MainEntry.main computes 'boundingBoxTriangles' via getBoundingBox() but the only installation, '// shapes.addAll(boundingBoxTriangles);', is commented out, leaving getBoundingBox() result unused in the active scene.
- [method:MainEntry.genRandomSpheres] MainEntry.genRandomSpheres constructs 'new Random(1)' with a fixed seed, so despite its name and random-looking placement, the 200-sphere scene generated in main is deterministic on every run.
- [method:ObjFileParser.parseObjFile] ObjFileParser.parseObjFile handles only 'v' and 'f' tokens, assumes each face has exactly three integer indices, ignores normals/materials, assigns every triangle the hardcoded color RgbColor.fromInt(123123), and unconditionally calls tri.getFlippedNormal().
- [class:ProgramArguments] ProgramArguments defines both SIZE_OF_WINDOW and SIZE_OF_SCENE as identical Dimension(320, 240), creating two names for the same size used respectively by MainEntry.main and CameraControlPanel.
- [method:CameraViewPanel.printStatsToImage] CameraViewPanel.printStatsToImage divides stats.getNodesVisited(), stats.getShapesVisited(), and stats.getRaysCast() by stats.getRaysCast() without a zero check, so a result with zero rays cast would throw ArithmeticException.
- [class:DataPointBuffer] DataPointBuffer and VideoDataPointBuffer duplicate fixed-size ArrayDeque buffering logic (removeFirst when at max size, add to end), differing mainly in Integer vs Long element type and VideoDataPointBuffer's time-based expiry.
- [dependency:commons-lang3] pom.xml declares org.apache.commons:commons-lang3:3.5, but none of the assigned source files import any org.apache.commons.lang3 class; the only Commons usage in the assigned files is org.apache.commons.math3 in ShapeUtils.

### explorer-overlap
- [method:RayTracer.getRefractionVector] RayTracer.getRefractionVector calls clamp(-1, 1, I.dot(N)) but clamp is defined as clamp(val, min, max), so -1 is treated as val and 1 as min, always returning 1 instead of clamping I.dot(N) to [-1,1].
- [method:RayTracer.fresnel] RayTracer.fresnel repeats the same incorrect clamp(-1, 1, I.dot(N)) call, so cosi is always 1 and the computed sint, Rs, Rp and kr are incorrect for non-normal incidence.
- [method:MengerSponge.mengerTriangleHit] MengerSponge.mengerTriangleHit initializes minHitT to Double.MIN_VALUE instead of Double.MAX_VALUE, so after the first hit the condition shapeHit.getT() < minHitT is false for positive t values and only the first hit is ever retained.
- [method:MengerSponge.normalAtSurfacePoint] MengerSponge.normalAtSurfacePoint unconditionally throws sun.reflect.generics.reflectiveObjects.NotImplementedException, an internal JDK API, so any RayTracer hit on a MengerSponge shape would fail when computing normalToShape.
- [method:ShapeFactory.correctNormal] ShapeFactory.correctNormal is private and never called within ShapeFactory, while MainEntry.getBoundingBox contains a duplicate correctNormal implementation, indicating duplicated dead helper logic in ShapeFactory.
- [method:MainEntry.main] MainEntry.main parses teapot via ObjFileParser.parseObjFile(Utils.tryGetResourceFile("teapot.obj")) and computes getBoundingBox(), but both shapes.addAll(teapot) and shapes.addAll(boundingBoxTriangles) are commented out, so neither contributes to the SceneModel.
- [method:KDTree.getLeafNodes] KDTree.getLeafNodes is private and never called; leaf traversal is performed directly via visitLeafNodes in KDTree.init, making getLeafNodes dead code in the assigned file.
- [method:KDTree.init] KDTree.init schedules a java.util.Timer every 5000ms reporting builtShapesCount, but builtShapesCount is incremented from parallel populateTree tasks submitted to Globals.executorService without synchronization, so progress reporting can be racy/inaccurate.

## Work items

- done: Remove dead class RayCastArguments (class-removal, entity=class:RayCastArguments)
- claimed: Add validation for unknown or non-public coordinate names (cleanup, entity=method:Vector3d.getCoordiateByName)
- ready: Assess genericizing DataPointBuffer to reduce duplication with VideoDataPointBuffer (investigation, entity=class:DataPointBuffer)
- ready: Deduplicate reversed clamp call in RayTracer.fresnel (cleanup, entity=method:RayTracer.fresnel)
- ready: Fix Fresnel coefficients for non-normal incidence (investigation, entity=method:RayTracer.fresnel)
- ready: Fix misleading minHitT initialization in mengerTriangleHit (cleanup, entity=method:MengerSponge.mengerTriangleHit)
- ready: Fix reversed clamp arguments in RayTracer.getRefractionVector (investigation, entity=method:RayTracer.getRefractionVector)
- ready: Fix tThatHitsLight calculation in RayTracer.isInShadow (investigation, entity=method:RayTracer.isInShadow)
- ready: Guard divisions by raysCast in CameraViewPanel.printStatsToImage (investigation, entity=method:CameraViewPanel.printStatsToImage)
- ready: Implement MengerSponge.normalAtSurfacePoint (investigation, entity=method:MengerSponge.normalAtSurfacePoint)
- ready: Make builtShapesCount thread-safe for parallel KDTree.init (migration, entity=method:KDTree.init)
- ready: Make Vector3d.ZERO final (cleanup, entity=class:Vector3d)
- blocked: Remove dead DataPointBuffer class (cleanup, entity=class:DataPointBuffer)
- ready: Remove dead KDTree.getLeafNodes method (cleanup, entity=method:KDTree.getLeafNodes)
- ready: Remove dead private method ShapeFactory.correctNormal (cleanup, entity=method:ShapeFactory.correctNormal)
- blocked: Remove dead RayCastArguments class (cleanup, entity=class:RayCastArguments)
- ready: Remove dead splitShapesByAxisAvgLongestAxis and helper splitShapesByAxisPoint (cleanup, entity=method:KDTree.splitShapesByAxisAvgLongestAxis)
- ready: Remove dead teapot parsing from MainEntry.main (cleanup, entity=method:MainEntry.main)
- blocked: Remove PointLight dead code (cleanup, entity=class:PointLight)
- ready: Remove unused commons-lang3 dependency from pom.xml (cleanup, entity=dependency:commons-lang3)
- ready: Remove unused Plane3d class (cleanup, entity=class:Plane3d)
- ready: Rename misspelled Iof field and make refractivity explicit (migration, entity=class:Surface)
- ready: Rename misspelled method getCoordiateByName to getCoordinateByName (migration, entity=method:Vector3d.getCoordiateByName)
- ready: Rename 'shitTerm' to 'shiftTerm' in Sphere3d.isHitByRay (cleanup, entity=method:Sphere3d.isHitByRay)
- ready: Rename Vector3D references to Vector3d (migration, entity=class:Vector3D)
- ready: Replace internal NotImplementedException in MengerSponge.normalAtSurfacePoint with a public exception type (migration, entity=class:MengerSponge)
- ready: Resolve mirroring axis discrepancy in Camera.iterateOverScreenRegion (investigation, entity=method:Camera.iterateOverScreenRegion)
- ready: Verify global usage and duplication of RayCastArguments (investigation, entity=class:RayCastArguments)

## Entity merges

- class:KDTreeImpl -> class:KDTree
- class:Vector3d -> class:Vector3D
- method:Vector3d.getCoordinateByName -> method:Vector3d.getCoordiateByName

## Live contradictions

- obs:probe-pointlight-keep <> obs:probe-pointlight-remove#2
- obs:explorer-geometry-8#1 <> obs:probe-dead-raycast-a#1

Raw audit trail: report.json
